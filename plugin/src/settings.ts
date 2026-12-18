// Plugin settings, stored per vault in .obsidian/plugins/zettelkasten/data.json.

export interface ZkSettings {
	/** Path to the zk-sidecar executable. */
	sidecarCommand: string;
	/** openai: any OpenAI-compatible API, Ollama by default. bedrock: Amazon Bedrock. */
	llmProvider: string;
	/** Any OpenAI-compatible API. Ollama by default. */
	llmBaseUrl: string;
	llmModel: string;
	llmApiKey: string;
	/** The model's context window in tokens, as text. */
	llmContext: string;
	embedModel: string;
	/** Bedrock only. Credentials stay in the AWS config: a profile name, or empty for the default chain. */
	awsRegion: string;
	awsProfile: string;
	/** Chromium for SingleFile. Empty means the sidecar finds one. */
	browserPath: string;
	/** A Python with ipykernel for code. Empty means the vault's own, in .zk/python. */
	pythonPath: string;
	/** Rebuild the communities daily at HH:MM, if the vault changed. Empty turns it off. */
	graphSchedule: string;
	/** Speech to text for videos: a faster-whisper model name. */
	whisperModel: string;
	/** auto, cpu or cuda. */
	whisperDevice: string;
	/** yt-dlp for video links. Empty means the one on PATH. */
	ytdlpPath: string;
}

export const DEFAULT_SETTINGS: ZkSettings = {
	sidecarCommand: '',
	llmProvider: 'openai',
	llmBaseUrl: 'http://127.0.0.1:11434/v1',
	llmModel: 'gemma3:27b',
	llmApiKey: '',
	llmContext: '8192',
	embedModel: 'nomic-embed-text',
	awsRegion: '',
	awsProfile: '',
	browserPath: '',
	pythonPath: '',
	graphSchedule: '03:00',
	whisperModel: 'large-v3-turbo',
	whisperDevice: 'auto',
	ytdlpPath: ''
};

/** Fill gaps from the defaults. Unknown keys from older versions are dropped. */
export function mergeSettings(saved: unknown): ZkSettings {
	const s = (saved && typeof saved === 'object' ? saved : {}) as Record<string, unknown>;
	const out = { ...DEFAULT_SETTINGS };
	for (const key of Object.keys(DEFAULT_SETTINGS) as (keyof ZkSettings)[]) {
		if (typeof s[key] === 'string') out[key] = s[key] as string;
	}
	return out;
}

/** The environment the sidecar reads its settings from. Secrets stay off the command line. */
export function sidecarEnv(s: ZkSettings): Record<string, string> {
	return {
		ZK_LLM_PROVIDER: s.llmProvider,
		ZK_AWS_REGION: s.awsRegion,
		ZK_AWS_PROFILE: s.awsProfile,
		ZK_LLM_BASE_URL: s.llmBaseUrl,
		ZK_LLM_MODEL: s.llmModel,
		ZK_LLM_API_KEY: s.llmApiKey,
		ZK_LLM_CONTEXT: s.llmContext,
		ZK_EMBED_MODEL: s.embedModel,
		ZK_BROWSER: s.browserPath,
		ZK_PYTHON: s.pythonPath,
		ZK_GRAPH_SCHEDULE: s.graphSchedule,
		ZK_WHISPER_MODEL: s.whisperModel,
		ZK_WHISPER_DEVICE: s.whisperDevice,
		ZK_YTDLP: s.ytdlpPath
	};
}
