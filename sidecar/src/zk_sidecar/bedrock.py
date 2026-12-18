"""Amazon Bedrock as the model provider.

Credentials come from the AWS config on this machine: a named profile, or the default chain
(environment, ~/.aws, SSO, an instance role). Nothing is stored by the plugin.

Each model goes to the client that serves it, the same way sharable_assets/llm/bedrock.go does:

- Claude 4.7 and later with a plain "anthropic." id: the Anthropic SDK's Mantle client.
- Claude 4.7 and later with a region prefix ("global.anthropic.", "us.anthropic.", …): the
  Anthropic SDK's bedrock-runtime client. Some models are served only there.
- Every other model, older Claude included: Bedrock's Converse API.
"""
import re
from collections.abc import Callable

Complete = Callable[[str, str], str]

#: "us.anthropic.claude-opus-5-5" → "claude-opus-5-5", major 5, minor 5.
CLAUDE_ID = re.compile(r'^(?:[a-z]+\.)?anthropic\.(claude-(?:opus|sonnet|haiku|fable|mythos)-(\d+)(?:-(\d+))?)(?:$|[-:])')

MAX_TOKENS = 16000
#: Converse caps output lower for many non-Claude models.
CONVERSE_MAX_TOKENS = 8192

CONVERSE, MANTLE, RUNTIME = 'converse', 'mantle', 'runtime'


def route(model: str) -> str:
    """Which client serves a model id."""
    m = CLAUDE_ID.match(model)
    if not m:
        return CONVERSE
    name, major = m[1], int(m[2])
    # A third number is a minor version only when it's short. A date (20250929) is not.
    minor = int(m[3]) if m[3] and len(m[3]) <= 2 else 0
    modern = 'fable' in name or 'mythos' in name or major > 4 or (major == 4 and minor >= 7)
    # Only the exact first-party form goes to the SDK. Versioned ids ("…-v1:0") use Converse.
    if not modern or not model.endswith(name):
        return CONVERSE
    return MANTLE if model.startswith('anthropic.') else RUNTIME


def _session(region: str, profile: str):
    import boto3

    return boto3.Session(region_name=region or None, profile_name=profile or None)


def _region(region: str, profile: str) -> str:
    """The region given, else the profile's own."""
    if region := region or _session('', profile).region_name or '':
        return region
    raise ValueError('Bedrock needs a region, such as us-east-1. Set it in the settings or in the AWS profile.')


def bedrock_complete(model: str, region: str, profile: str = '') -> Complete:
    region = _region(region, profile)
    how = route(model)
    if how == CONVERSE:
        from botocore.config import Config

        client = _session(region, profile).client(
            'bedrock-runtime', config=Config(read_timeout=600, retries={'max_attempts': 2}))

        def complete(system: str, user: str) -> str:
            r = client.converse(
                modelId=model,
                system=[{'text': system}],
                messages=[{'role': 'user', 'content': [{'text': user}]}],
                inferenceConfig={'maxTokens': CONVERSE_MAX_TOKENS, 'temperature': 0.2},
            )
            parts = r['output']['message']['content']
            return ''.join(p.get('text', '') for p in parts)

        return complete

    from anthropic import AnthropicBedrock, AnthropicBedrockMantle

    cls = AnthropicBedrockMantle if how == MANTLE else AnthropicBedrock
    client = cls(aws_region=region, aws_profile=profile or None, timeout=600, max_retries=1)

    def complete(system: str, user: str) -> str:
        # Current Claude models take no sampling settings. Streaming keeps long replies
        # inside the request timeout.
        with client.messages.stream(
            model=model,
            max_tokens=MAX_TOKENS,
            system=system,
            messages=[{'role': 'user', 'content': user}],
        ) as stream:
            msg = stream.get_final_message()
        return ''.join(b.text for b in msg.content if b.type == 'text')

    return complete


def bedrock_models(region: str, profile: str = '') -> list[str]:
    """The account's text models: on-demand foundation models, then inference profiles
    (the "us." and "global." ids that newer models need)."""
    region = _region(region, profile)
    from botocore.config import Config

    client = _session(region, profile).client(
        'bedrock', config=Config(connect_timeout=5, read_timeout=10, retries={'max_attempts': 1}))
    out = [m['modelId'] for m in client.list_foundation_models(byOutputModality='TEXT')['modelSummaries']
           if 'ON_DEMAND' in m.get('inferenceTypesSupported', [])]
    for page in client.get_paginator('list_inference_profiles').paginate():
        out += [p['inferenceProfileId'] for p in page['inferenceProfileSummaries']]
    return sorted(set(out))
