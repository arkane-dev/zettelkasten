"""Settings the plugin passes in through the environment.

Secrets go through the environment, not the command line, so they don't show up in `ps`.
"""
import glob
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


def find_single_file() -> str:
    """SingleFile CLI: on PATH, or next to this Python (make setup installs it into the venv)."""
    local = Path(sys.executable).parent / 'single-file'
    return shutil.which('single-file') or (str(local) if local.exists() else '')


def find_browser() -> str:
    """A Chromium for SingleFile: the system one, or the newest Playwright download."""
    for name in ('chromium', 'chromium-browser', 'google-chrome-stable', 'google-chrome'):
        if path := shutil.which(name):
            return path
    found = sorted(glob.glob(os.path.expanduser('~/.cache/ms-playwright/chromium-*/chrome-linux*/chrome')))
    return found[-1] if found else ''


@dataclass(frozen=True)
class Config:
    vault: Path
    token: str
    #: openai: any OpenAI-compatible API, Ollama by default. bedrock: Amazon Bedrock.
    llm_provider: str = 'openai'
    llm_base_url: str = 'http://127.0.0.1:11434/v1'
    llm_model: str = 'gemma3:27b'
    llm_api_key: str = ''
    #: The model's context window in tokens. Long documents are split to fit it.
    llm_context: int = 8192
    embed_model: str = 'nomic-embed-text'
    #: Bedrock only. Credentials come from the AWS config: this profile, or the default chain.
    aws_region: str = ''
    aws_profile: str = ''
    single_file: str = ''
    browser: str = ''
    #: A Python with ipykernel for code. Empty means the vault's own, in .zk/python.
    python: str = ''
    #: Kernels with nothing to do shut down after this long.
    kernel_idle_minutes: float = 60
    #: When to rebuild the communities each day, HH:MM. Empty or 'off' turns it off.
    graph_schedule: str = '03:00'
    #: Speech to text for videos: a faster-whisper model, and auto, cpu or cuda.
    whisper_model: str = 'large-v3-turbo'
    whisper_device: str = 'auto'
    #: yt-dlp for video links. Empty means the one on PATH.
    ytdlp: str = ''
    #: Language data for the phrase extractor, shared by every vault.
    data_dir: Path = Path('~/.cache/zk-sidecar').expanduser()

    @classmethod
    def from_env(cls, vault: Path, env: dict[str, str] | None = None) -> 'Config':
        env = os.environ if env is None else env
        token = env.get('ZK_TOKEN', '')
        if not token:
            raise ValueError('ZK_TOKEN is not set')
        defaults = cls(vault=vault, token=token)
        try:
            context = int(env.get('ZK_LLM_CONTEXT') or defaults.llm_context)
        except ValueError:
            raise ValueError('ZK_LLM_CONTEXT must be a whole number of tokens') from None
        schedule = env.get('ZK_GRAPH_SCHEDULE', defaults.graph_schedule)
        from .graph.schedule import parse
        parse(schedule)  # a bad time stops the sidecar here, with a message
        provider = (env.get('ZK_LLM_PROVIDER') or defaults.llm_provider).lower()
        if provider not in ('openai', 'bedrock'):
            raise ValueError('ZK_LLM_PROVIDER must be openai or bedrock')
        return cls(
            vault=vault,
            token=token,
            llm_provider=provider,
            aws_region=env.get('ZK_AWS_REGION') or env.get('AWS_REGION') or env.get('AWS_DEFAULT_REGION') or '',
            aws_profile=env.get('ZK_AWS_PROFILE', ''),
            llm_base_url=env.get('ZK_LLM_BASE_URL') or defaults.llm_base_url,
            llm_model=env.get('ZK_LLM_MODEL') or defaults.llm_model,
            llm_api_key=env.get('ZK_LLM_API_KEY', ''),
            llm_context=max(context, 2048),
            embed_model=env.get('ZK_EMBED_MODEL') or defaults.embed_model,
            single_file=env.get('ZK_SINGLE_FILE') or find_single_file(),
            browser=env.get('ZK_BROWSER') or find_browser(),
            python=env.get('ZK_PYTHON', ''),
            graph_schedule=schedule,
            whisper_model=env.get('ZK_WHISPER_MODEL') or defaults.whisper_model,
            whisper_device=env.get('ZK_WHISPER_DEVICE') or defaults.whisper_device,
            ytdlp=env.get('ZK_YTDLP', ''),
        )

    def complete(self):
        """The model the summaries, the claim check and the reports use."""
        if self.llm_provider == 'bedrock':
            from .bedrock import bedrock_complete
            return bedrock_complete(self.llm_model, self.aws_region, self.aws_profile)
        from .summarise import openai_complete
        return openai_complete(self.llm_base_url, self.llm_model, self.llm_api_key)

    def models(self) -> list[str]:
        if self.llm_provider == 'bedrock':
            from .bedrock import bedrock_models
            return bedrock_models(self.aws_region, self.aws_profile)
        from .summarise import list_models
        return list_models(self.llm_base_url, self.llm_api_key)

    def where(self) -> str:
        """The model API, named for messages."""
        if self.llm_provider == 'bedrock':
            return f'Bedrock in {self.aws_region or "no region"}' + (f' (profile {self.aws_profile})' if self.aws_profile else '')
        return self.llm_base_url

    def public(self) -> dict:
        """Settings safe to send back to the plugin. The key is never sent."""
        return {
            'vault': str(self.vault),
            'llm_provider': self.llm_provider,
            'llm_base_url': self.llm_base_url,
            'aws_region': self.aws_region,
            'aws_profile': self.aws_profile,
            'llm_model': self.llm_model,
            'llm_context': self.llm_context,
            'has_api_key': bool(self.llm_api_key),
            'embed_model': self.embed_model,
            'single_file': self.single_file,
            'browser': self.browser,
            'python': self.python,
            'graph_schedule': self.graph_schedule,
            'whisper_model': self.whisper_model,
            'whisper_device': self.whisper_device,
            'ytdlp': self.ytdlp or shutil.which('yt-dlp') or '',
            'ffmpeg': shutil.which('ffmpeg') or '',
        }
