import { App, FileSystemAdapter, Notice, Plugin, PluginSettingTab, Setting, TFile, TextComponent, requestUrl } from 'obsidian';
import { spawn } from 'child_process';
import { DEFAULT_SETTINGS, ZkSettings, mergeSettings, sidecarEnv } from './settings';
import { Sidecar, SidecarState } from './sidecar';
import { registerReaders } from './readers';
import { AddSourceModal, Ingest } from './ingest';
import { WorkModal, registerParts } from './parts';
import { isSourceFile } from './jobs';
import { CodeRunner } from './codeblocks';
import { NOTEBOOK_VIEW, NotebookView, createNotebook } from './notebook';
import { COMMUNITY_VIEW, CommunityView, openCommunityView, rebuildCommunities } from './communities';

const LABELS: Record<SidecarState, string> = {
	stopped: 'ZK: stopped',
	starting: 'ZK: starting…',
	ready: 'ZK: ready',
	error: 'ZK: error'
};

export default class Zettelkasten extends Plugin {
	settings: ZkSettings = { ...DEFAULT_SETTINGS };
	sidecar!: Sidecar;
	ingest!: Ingest;
	code!: CodeRunner;
	private status!: HTMLElement;

	async onload() {
		this.settings = mergeSettings(await this.loadData());

		this.status = this.addStatusBarItem();
		this.status.addClass('zk-status', 'mod-clickable');
		this.status.setAttr('role', 'button');
		this.status.setAttr('tabindex', '0');
		this.registerDomEvent(this.status, 'click', () => this.onStatusClick());
		this.registerDomEvent(this.status, 'keydown', (e: KeyboardEvent) => {
			if (e.key === 'Enter' || e.key === ' ') {
				e.preventDefault();
				this.onStatusClick();
			}
		});

		this.sidecar = new Sidecar({
			spawn,
			request: async (url, headers, init) => {
				const r = await requestUrl({ url, headers, ...init, throw: false });
				let json: unknown = null;
				try {
					json = r.json;
				} catch {
					// not JSON
				}
				return { status: r.status, json };
			},
			onChange: (state) => {
				this.showState(state);
				if (state === 'ready') {
					this.code?.refreshKernels();
					this.app.workspace.getLeavesOfType(COMMUNITY_VIEW).forEach((l) => (l.view as CommunityView).reload?.());
				}
			}
		});
		this.showState('stopped');

		this.addCommand({ id: 'restart-sidecar', name: 'Restart the sidecar', callback: () => this.startSidecar(true) });
		this.addCommand({ id: 'stop-sidecar', name: 'Stop the sidecar', callback: () => this.sidecar.stop() });
		this.addCommand({ id: 'sidecar-logs', name: 'Copy the sidecar log', callback: () => this.copyLogs() });
		this.addSettingTab(new ZkSettingTab(this.app, this));

		registerReaders(this);
		this.ingest = new Ingest(this);
		const addSource = () => new AddSourceModal(this.app, this.ingest, () => new WorkModal(this).open()).open();
		registerParts(this);
		this.ribbon(this.addRibbonIcon('book-plus', 'Add a source', addSource));
		this.addCommand({ id: 'add-source', name: 'Add a source', callback: addSource });
		this.addCommand({
			id: 'recapture',
			name: 'Capture this web page again',
			checkCallback: (checking) => {
				const file = this.app.workspace.getActiveFile();
				if (!this.ingest.isWebSource(file)) return false;
				if (!checking) this.ingest.recapture(this.ingest.sourceSlug(file)!);
				return true;
			}
		});
		this.addCommand({
			id: 'summarise',
			name: 'Summarise this source again',
			checkCallback: (checking) => {
				const file = this.app.workspace.getActiveFile();
				const slug = this.ingest.sourceSlug(file);
				const part = slug ? null : this.ingest.partOf(file);
				if (!slug && !part) return false;
				if (!checking) {
					if (slug) this.ingest.summarise(slug);
					else this.ingest.summarisePart(...part!);
				}
				return true;
			}
		});
		this.registerEvent(
			this.app.workspace.on('file-menu', (menu, file) => {
				if (!(file instanceof TFile) || file.path.startsWith('Sources/') || !isSourceFile(file.name)) return;
				menu.addItem((item) =>
					item
						.setTitle('Add as a source')
						.setIcon('book-plus')
						.onClick(() => this.ingest.addVaultFile(file))
				);
			})
		);

		this.code = new CodeRunner(this);
		this.code.register('python');
		this.registerView(NOTEBOOK_VIEW, (leaf) => new NotebookView(leaf, this));
		this.registerExtensions(['ipynb'], NOTEBOOK_VIEW);
		this.addCommand({ id: 'new-notebook', name: 'New notebook', callback: () => createNotebook(this) });
		const onNote = (id: string, name: string, fn: (file: TFile) => unknown) =>
			this.addCommand({
				id,
				name,
				checkCallback: (checking) => {
					const file = this.app.workspace.getActiveFile();
					if (!file || (file.extension !== 'md' && file.extension !== 'ipynb')) return false;
					if (!checking) fn(file);
					return true;
				}
			});
		onNote('run-all-code', 'Run all code in this note', (f) => {
			if (f.extension === 'md') this.code.runAll(f);
			else new Notice('Use Run all in the notebook toolbar.');
		});
		onNote('interrupt-code', 'Stop the running code', (f) => this.code.interrupt(f.path));
		onNote('restart-kernel', "Restart this file's kernel", (f) => this.code.restart(f.path));
		onNote('clear-code-output', 'Clear code output in this note', (f) => this.code.clearAll(f.path));
		this.registerEvent(this.app.vault.on('delete', (f) => this.code.shutdown(f.path)));
		this.registerEvent(this.app.vault.on('rename', (_f, old) => this.code.shutdown(old)));

		this.registerView(COMMUNITY_VIEW, (leaf) => new CommunityView(leaf, this));
		this.ribbon(this.addRibbonIcon('network', 'Open the community graph', () => openCommunityView(this)));
		this.addCommand({ id: 'open-communities', name: 'Open the community graph', callback: () => openCommunityView(this) });
		this.addCommand({ id: 'rebuild-communities', name: 'Rebuild communities', callback: () => rebuildCommunities(this) });
		this.addCommand({
			id: 'rebuild-communities-all',
			name: 'Rebuild communities and rewrite every report',
			callback: () => rebuildCommunities(this, true)
		});

		this.app.workspace.onLayoutReady(() => this.startSidecar(false));
	}

	/** Ribbon icons come as plain divs with a label. A role makes the label valid for screen readers. */
	private ribbon(el: HTMLElement) {
		el.setAttr('role', 'button');
	}

	onunload() {
		this.sidecar?.stop();
	}

	async saveSettings() {
		await this.saveData(this.settings);
	}

	vaultPath(): string {
		const adapter = this.app.vault.adapter;
		if (!(adapter instanceof FileSystemAdapter)) throw new Error('Zettelkasten needs a desktop vault.');
		return adapter.getBasePath();
	}

	async startSidecar(announce: boolean) {
		try {
			const info = await this.sidecar.start(
				this.settings.sidecarCommand,
				this.vaultPath(),
				sidecarEnv(this.settings)
			);
			if (announce) new Notice(`Zettelkasten sidecar ${info.version} is ready.`);
		} catch (e) {
			new Notice(`Zettelkasten: ${(e as Error).message}`, 8000);
			console.error('zettelkasten:', e, '\n', this.sidecar.logs);
		}
	}

	private onStatusClick() {
		if (this.sidecar.state === 'ready' || this.sidecar.state === 'starting') {
			const info = this.sidecar.info;
			new Notice(info ? `Sidecar ${info.version} on port ${info.port}.` : 'The sidecar is starting.');
		} else {
			this.startSidecar(true);
		}
	}

	private showState(state: SidecarState) {
		this.status.setText(LABELS[state]);
		this.status.dataset.state = state;
		const hint = state === 'ready' ? 'Show sidecar details' : state === 'starting' ? 'Starting' : 'Start the sidecar';
		this.status.setAttr('aria-label', `${LABELS[state]}. ${hint}`);
		this.status.setAttr('title', state === 'error' ? this.sidecar.error : hint);
	}

	private async copyLogs() {
		await navigator.clipboard.writeText(this.sidecar.logs || '(no output)');
		new Notice('Sidecar log copied.');
	}
}

class ZkSettingTab extends PluginSettingTab {
	private changed = false;

	constructor(app: App, private plugin: Zettelkasten) {
		super(app, plugin);
	}

	display() {
		const { containerEl } = this;
		containerEl.empty();

		new Setting(containerEl).setName('Sidecar').setHeading();
		new Setting(containerEl)
			.setName('Sidecar command')
			.setDesc('Full path to zk-sidecar, for example …/zettelkasten/.venv/bin/zk-sidecar.')
			.addText((t) => this.bind(t, 'sidecarCommand', '/path/to/zk-sidecar'));
		new Setting(containerEl)
			.setName('Browser for saving pages')
			.setDesc('Chromium or Chrome. Leave empty to find one.')
			.addText((t) => this.bind(t, 'browserPath', 'auto'));

		new Setting(containerEl)
			.setName('Python for code')
			.setDesc('A Python with ipykernel. Leave empty to use this vault\'s own, made in .zk/python on the first run.')
			.addText((t) => this.bind(t, 'pythonPath', 'vault Python'));

		new Setting(containerEl).setName('Videos').setHeading();
		const ytdlp = new Setting(containerEl)
			.setName('yt-dlp')
			.addText((t) => this.bind(t, 'ytdlpPath', 'on PATH'));
		this.describeVideoTools(ytdlp);
		new Setting(containerEl)
			.setName('Speech to text model')
			.setDesc('A faster-whisper model. large-v3-turbo is accurate and quick. small and base are quicker on the CPU.')
			.addText((t) => this.bind(t, 'whisperModel', DEFAULT_SETTINGS.whisperModel));
		new Setting(containerEl)
			.setName('Run speech to text on')
			.setDesc('Auto uses the GPU when the video-gpu extra is installed, and the CPU otherwise.')
			.addDropdown((d) => {
				d.addOptions({ auto: 'Auto', cpu: 'CPU', cuda: 'GPU (CUDA)' }).setValue(this.plugin.settings.whisperDevice || 'auto');
				d.selectEl.setAttr('aria-label', 'Run speech to text on');
				d.onChange(async (v) => {
					this.plugin.settings.whisperDevice = v;
					this.changed = true;
					await this.plugin.saveSettings();
				});
			});

		new Setting(containerEl).setName('Communities').setHeading();
		new Setting(containerEl)
			.setName('Rebuild daily at')
			.setDesc('HH:MM. Runs only if the vault changed, and only while Obsidian is open. Leave empty to turn it off.')
			.addText((t) => this.bind(t, 'graphSchedule', 'off'));

		new Setting(containerEl).setName('Models').setHeading();
		const bedrock = this.plugin.settings.llmProvider === 'bedrock';
		new Setting(containerEl)
			.setName('Provider')
			.setDesc('Summaries, the claim check and community reports use this model.')
			.addDropdown((d) => {
				d.addOptions({ openai: 'OpenAI-compatible API (Ollama)', bedrock: 'Amazon Bedrock' }).setValue(bedrock ? 'bedrock' : 'openai');
				d.selectEl.setAttr('aria-label', 'Model provider');
				d.onChange(async (v) => {
					this.plugin.settings.llmProvider = v;
					this.changed = true;
					await this.plugin.saveSettings();
					this.display();
				});
			});
		if (bedrock) {
			new Setting(containerEl)
				.setName('AWS region')
				.setDesc('Where the model runs, such as us-east-1.')
				.addText((t) => this.bind(t, 'awsRegion', 'us-east-1'));
			new Setting(containerEl)
				.setName('AWS profile')
				.setDesc('A profile from your AWS config. Leave empty for the default credentials. The plugin never stores AWS keys.')
				.addText((t) => this.bind(t, 'awsProfile', 'default'));
		} else {
			new Setting(containerEl)
				.setName('API base URL')
				.setDesc('Any OpenAI-compatible API. Ollama runs at http://127.0.0.1:11434/v1.')
				.addText((t) => this.bind(t, 'llmBaseUrl', DEFAULT_SETTINGS.llmBaseUrl));
		}
		const model = new Setting(containerEl)
			.setName(bedrock ? 'Model ID' : 'Model')
			.addText((t) => this.bind(t, 'llmModel', bedrock ? 'global.anthropic.claude-sonnet-5-5' : DEFAULT_SETTINGS.llmModel));
		this.describeModels(model);
		if (!bedrock) {
			new Setting(containerEl)
				.setName('API key')
				.setDesc('Leave empty for Ollama. Stored as plain text in this vault\'s plugin data.')
				.addText((t) => {
					t.inputEl.type = 'password';
					this.bind(t, 'llmApiKey', '');
				});
		}
		new Setting(containerEl)
			.setName('Context length')
			.setDesc('The model\'s context window in tokens. Long sources are split to fit it.')
			.addText((t) => {
				t.inputEl.type = 'number';
				this.bind(t, 'llmContext', DEFAULT_SETTINGS.llmContext);
			});
		new Setting(containerEl)
			.setName('Embedding model')
			.addText((t) => this.bind(t, 'embedModel', DEFAULT_SETTINGS.embedModel));
	}

	/** Say which models the API has, and warn if the chosen one isn't there. */
	private async describeModels(setting: Setting) {
		setting.setDesc('Checking the model API…');
		try {
			const r = await this.plugin.sidecar.get<{ ok: boolean; error: string; models: string[]; model: string; found: boolean }>('/models');
			const desc = createFragment((f) => {
				if (!r.ok) {
					f.createSpan({ cls: 'zk-error', text: r.error });
					return;
				}
				if (!r.found) f.createSpan({ cls: 'zk-error', text: `${r.model} is not installed. ` });
				f.appendText(r.models.length ? `Available: ${r.models.join(', ')}.` : 'The API lists no models.');
			});
			setting.setDesc(desc);
		} catch (e) {
			setting.setDesc(`Start the sidecar to check the models. ${(e as Error).message}`);
		}
	}

	/** Say whether yt-dlp and ffmpeg were found. */
	private async describeVideoTools(setting: Setting) {
		const base = 'Downloads video links. You install it: the plugin doesn\'t ship it. ';
		try {
			const c = await this.plugin.sidecar.get<{ ytdlp: string; ffmpeg: string }>('/config');
			setting.setDesc(
				createFragment((f) => {
					f.appendText(base);
					if (c.ytdlp) f.appendText(`Found: ${c.ytdlp}. `);
					else {
						f.createSpan({ cls: 'zk-error', text: 'Not found. ' });
						f.createEl('a', { text: 'Install yt-dlp', href: 'https://github.com/yt-dlp/yt-dlp#installation' });
						f.appendText('. ');
					}
					f.appendText(c.ffmpeg ? 'ffmpeg found: videos up to 1080p.' : 'No ffmpeg: videos come as the best single file, often 360p. The transcript is the same.');
				})
			);
		} catch {
			setting.setDesc(base + 'Start the sidecar to check for it.');
		}
	}

	/** Restart the sidecar once the settings close, if anything changed. */
	hide() {
		if (this.changed) this.plugin.startSidecar(true);
		this.changed = false;
	}

	private bind(t: TextComponent, key: keyof ZkSettings, placeholder: string) {
		t.setPlaceholder(placeholder);
		t.setValue(this.plugin.settings[key]);
		t.onChange(async (v) => {
			this.plugin.settings[key] = v.trim();
			this.changed = true;
			await this.plugin.saveSettings();
		});
	}
}
