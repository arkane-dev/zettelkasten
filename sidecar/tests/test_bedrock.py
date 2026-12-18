"""Bedrock with no AWS account: botocore's Stubber for Converse and the model list, and a
fake transport for the Anthropic SDK clients."""
import json
from pathlib import Path

import boto3
import httpx2
import pytest
from botocore.stub import Stubber
from fastapi.testclient import TestClient

from zk_sidecar import bedrock
from zk_sidecar.app import create_app
from zk_sidecar.config import Config

TOKEN = 't' * 32


@pytest.fixture(autouse=True)
def fake_aws(monkeypatch, tmp_path):
    """Credentials that sign requests but reach nothing. ~/.aws is never read."""
    monkeypatch.setenv('AWS_ACCESS_KEY_ID', 'AKIDEXAMPLE')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'secret')
    monkeypatch.setenv('AWS_CONFIG_FILE', str(tmp_path / 'none'))
    monkeypatch.setenv('AWS_SHARED_CREDENTIALS_FILE', str(tmp_path / 'none'))
    for k in ('AWS_PROFILE', 'AWS_SESSION_TOKEN', 'AWS_REGION', 'AWS_DEFAULT_REGION'):
        monkeypatch.delenv(k, raising=False)


@pytest.mark.parametrize('model,want', [
    ('anthropic.claude-opus-5-5', bedrock.MANTLE),
    ('anthropic.claude-opus-4-7', bedrock.MANTLE),
    ('global.anthropic.claude-fable-5-2', bedrock.RUNTIME),
    ('us.anthropic.claude-sonnet-5-5', bedrock.RUNTIME),
    ('us.anthropic.claude-sonnet-4-5-20250929-v1:0', bedrock.CONVERSE),
    ('anthropic.claude-3-5-haiku-20241022-v1:0', bedrock.CONVERSE),
    ('anthropic.claude-opus-4-1-20250805-v1:0', bedrock.CONVERSE),
    ('us.anthropic.claude-opus-5-5-v1:0', bedrock.CONVERSE),
    ('meta.llama3-3-70b-instruct-v1:0', bedrock.CONVERSE),
    ('amazon.nova-pro-v1:0', bedrock.CONVERSE),
])
def test_route(model, want):
    assert bedrock.route(model) == want


def stub_client(monkeypatch, service):
    """Every boto3 client for this service comes back stubbed."""
    real = boto3.Session.client
    client = real(boto3.Session(region_name='eu-west-1'), service)
    stub = Stubber(client)
    monkeypatch.setattr(boto3.Session, 'client', lambda self, name, **kw: client if name == service else real(self, name, **kw))
    return stub


def test_converse(monkeypatch):
    stub = stub_client(monkeypatch, 'bedrock-runtime')
    stub.add_response('converse', {
        'output': {'message': {'role': 'assistant', 'content': [{'text': 'A summary.'}, {'text': ' More.'}]}},
        'stopReason': 'end_turn', 'usage': {'inputTokens': 9, 'outputTokens': 3, 'totalTokens': 12},
        'metrics': {'latencyMs': 5},
    }, {
        'modelId': 'amazon.nova-pro-v1:0',
        'system': [{'text': 'Summarise.'}],
        'messages': [{'role': 'user', 'content': [{'text': 'The text.'}]}],
        'inferenceConfig': {'maxTokens': bedrock.CONVERSE_MAX_TOKENS, 'temperature': 0.2},
    })
    with stub:
        complete = bedrock.bedrock_complete('amazon.nova-pro-v1:0', 'eu-west-1')
        assert complete('Summarise.', 'The text.') == 'A summary. More.'
    stub.assert_no_pending_responses()


def test_models(monkeypatch):
    stub = stub_client(monkeypatch, 'bedrock')
    stub.add_response('list_foundation_models', {'modelSummaries': [
        {'modelArn': 'arn:a', 'modelId': 'amazon.nova-pro-v1:0', 'inferenceTypesSupported': ['ON_DEMAND']},
        {'modelArn': 'arn:b', 'modelId': 'anthropic.claude-opus-5-5', 'inferenceTypesSupported': ['ON_DEMAND']},
        {'modelArn': 'arn:c', 'modelId': 'meta.llama-tuned', 'inferenceTypesSupported': ['PROVISIONED']},
    ]}, {'byOutputModality': 'TEXT'})
    profile = {'inferenceProfileName': 'p', 'inferenceProfileArn': 'arn:p', 'models': [{'modelArn': 'arn:m'}], 'status': 'ACTIVE', 'type': 'SYSTEM_DEFINED'}
    stub.add_response('list_inference_profiles', {
        'inferenceProfileSummaries': [{**profile, 'inferenceProfileId': 'us.anthropic.claude-sonnet-5-5'}], 'nextToken': 'n'}, {})
    stub.add_response('list_inference_profiles', {
        'inferenceProfileSummaries': [{**profile, 'inferenceProfileId': 'global.anthropic.claude-fable-5-2'}]}, {'nextToken': 'n'})
    with stub:
        assert bedrock.bedrock_models('eu-west-1') == [
            'amazon.nova-pro-v1:0', 'anthropic.claude-opus-5-5',
            'global.anthropic.claude-fable-5-2', 'us.anthropic.claude-sonnet-5-5']


def sse(*events):
    return ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()


MESSAGE = [
    {'type': 'message_start', 'message': {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': 'm',
                                          'content': [], 'stop_reason': None, 'stop_sequence': None,
                                          'usage': {'input_tokens': 5, 'output_tokens': 0}}},
    {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
    {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'Claude says '}},
    {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'hello.'}},
    {'type': 'content_block_stop', 'index': 0},
    {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn', 'stop_sequence': None}, 'usage': {'output_tokens': 4}},
    {'type': 'message_stop'},
]


@pytest.mark.parametrize('model,host', [
    ('anthropic.claude-opus-5-5', 'bedrock-mantle.eu-west-1.api.aws'),
    ('global.anthropic.claude-fable-5-2', 'bedrock-runtime.eu-west-1.amazonaws.com'),
])
def test_claude_clients(monkeypatch, model, host):
    seen = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, headers={'content-type': 'text/event-stream'}, content=sse(*MESSAGE))

    import anthropic
    for cls in (anthropic.AnthropicBedrock, anthropic.AnthropicBedrockMantle):
        orig = cls.__init__
        monkeypatch.setattr(cls, '__init__', lambda self, *a, _o=orig, **kw: _o(self, *a, http_client=httpx2.Client(transport=httpx2.MockTransport(handler)), **kw))
    complete = bedrock.bedrock_complete(model, 'eu-west-1')
    try:
        reply = complete('Be brief.', 'Hi.')
    except Exception:  # noqa: BLE001  bedrock-runtime replies in AWS event-stream framing, not faked here
        reply = None
    req = seen[0]
    assert req.url.host == host
    body = json.loads(req.content)
    assert body['system'] == 'Be brief.' and body['messages'] == [{'role': 'user', 'content': 'Hi.'}]
    assert 'temperature' not in body
    assert 'authorization' in {k.lower() for k in req.headers}  # SigV4 signed
    if host.startswith('bedrock-mantle'):
        assert body['model'] == model and reply == 'Claude says hello.'
    else:
        assert model in str(req.url)


def test_region_is_required():
    with pytest.raises(ValueError, match='region'):
        bedrock.bedrock_complete('amazon.nova-pro-v1:0', '')


def test_region_from_the_profile(tmp_path: Path, monkeypatch):
    (tmp_path / 'config').write_text('[profile research]\nregion = ap-southeast-2\n')
    monkeypatch.setenv('AWS_CONFIG_FILE', str(tmp_path / 'config'))
    assert bedrock._region('', 'research') == 'ap-southeast-2'
    assert bedrock._region('eu-west-1', 'research') == 'eu-west-1'


def test_config_from_env(tmp_path: Path):
    c = Config.from_env(tmp_path, {'ZK_TOKEN': TOKEN, 'ZK_LLM_PROVIDER': 'Bedrock', 'ZK_AWS_REGION': 'eu-west-1',
                                   'ZK_AWS_PROFILE': 'research', 'ZK_LLM_MODEL': 'anthropic.claude-opus-5-5'})
    assert (c.llm_provider, c.aws_region, c.aws_profile) == ('bedrock', 'eu-west-1', 'research')
    assert c.public()['aws_profile'] == 'research' and 'Bedrock in eu-west-1' in c.where()
    assert Config.from_env(tmp_path, {'ZK_TOKEN': TOKEN, 'AWS_REGION': 'us-west-2'}).aws_region == 'us-west-2'
    with pytest.raises(ValueError, match='openai or bedrock'):
        Config.from_env(tmp_path, {'ZK_TOKEN': TOKEN, 'ZK_LLM_PROVIDER': 'vertex'})


def test_models_route_uses_bedrock(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(bedrock, 'bedrock_models', lambda region, profile: ['anthropic.claude-opus-5-5'])
    app = create_app(Config(vault=tmp_path, token=TOKEN, llm_provider='bedrock', aws_region='eu-west-1',
                            llm_model='anthropic.claude-opus-5-5', graph_schedule='off'))
    body = TestClient(app).get('/models', headers={'Authorization': f'Bearer {TOKEN}'}).json()
    assert body['ok'] and body['found']


def test_models_route_says_where_bedrock_failed(tmp_path: Path, monkeypatch):
    def fail(region, profile):
        raise RuntimeError('Unable to locate credentials')
    monkeypatch.setattr(bedrock, 'bedrock_models', fail)
    app = create_app(Config(vault=tmp_path, token=TOKEN, llm_provider='bedrock', aws_region='eu-west-1',
                            aws_profile='research', graph_schedule='off'))
    body = TestClient(app).get('/models', headers={'Authorization': f'Bearer {TOKEN}'}).json()
    assert not body['ok'] and body['error'].startswith('Bedrock in eu-west-1 (profile research) did not answer: Unable to locate')
