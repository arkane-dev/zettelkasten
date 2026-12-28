// Adding sources: a modal for URLs and files, plus commands and the file menu.

import { App, FileSystemAdapter, Modal, Notice, Setting, TFile } from 'obsidian';
import type Zettelkasten from './main';
import { FILE_TYPES, MEDIA_TYPES, Job, follow, isMediaFile, isSourceFile, isVideoLink, outcome, progress } from './jobs';
import { partFromNotePath, slugFromNotePath } from './notes';

export interface Upload {
	name: string;
	data?: ArrayBuffer;
	/** A file on this machine. Videos go by path, so a big one never sits in memory here. */
	path?: string;
}

/** Where a picked or dropped file is on disk, if Electron says. */
export function pathOf(file: File): string {
	try {
		// eslint-disable-next-line @typescript-eslint/no-require-imports
		const electron = (window as unknown as { require?: (m: string) => { webUtils?: { getPathForFile(f: File): string } } }).require?.('electron');
		const p = electron?.webUtils?.getPathForFile(file);
		if (p) return p;
	} catch {
		// not Electron, or an older one
	}
	return (file as File & { path?: string }).path ?? '';
}

export class Ingest {
	constructor(private plugin: Zettelkasten) {}

	private get app(): App {
		return this.plugin.app;
	}

	addUrl(url: string) {
		this.run(url, () => this.plugin.sidecar.post<Job>('/sources/url', { url }), true);
	}

	/** A video link: downloaded with yt-dlp, then transcribed and summarised. */
	addVideo(url: string) {
		this.run(url, () => this.plugin.sidecar.post<Job>('/sources/video', { url }), true);
	}

	addFiles(files: Upload[]) {
		files.forEach((f, i) =>
			this.run(
				f.name,
				() =>
					f.path && isMediaFile(f.name)
						? this.plugin.sidecar.post<Job>('/sources/path', { path: f.path })
						: this.plugin.sidecar.post<Job>(`/sources/file?name=${encodeURIComponent(f.name)}`, f.data, 'application/octet-stream'),
				i === 0
			)
		);
	}

	/** A file in the vault, by path when it's a video. */
	async addVaultFile(file: TFile) {
		const adapter = this.app.vault.adapter;
		if (isMediaFile(file.name) && adapter instanceof FileSystemAdapter) {
			this.addFiles([{ name: file.name, path: adapter.getFullPath(file.path) }]);
		} else {
			this.addFiles([{ name: file.name, data: await this.app.vault.readBinary(file) }]);
		}
	}

	recapture(slug: string) {
		this.run(slug, () => this.plugin.sidecar.post<Job>(`/sources/${encodeURIComponent(slug)}/recapture`), false);
	}

	summarise(slug: string) {
		this.run(slug, () => this.plugin.sidecar.post<Job>(`/sources/${encodeURIComponent(slug)}/summarise`), false);
	}

	summarisePart(work: string, part: string) {
		this.run(part, () => this.plugin.sidecar.post<Job>(`/sources/${encodeURIComponent(work)}/parts/${encodeURIComponent(part)}/summarise`), false);
	}

	/** [work, part] for a chapter or page-range part's note. Passages have no summary. */
	partOf(file: TFile | null): [string, string] | null {
		if (!file) return null;
		const ids = partFromNotePath(file.path);
		const fm = this.app.metadataCache.getFileCache(file)?.frontmatter;
		return ids && fm?.type === 'part' && fm?.kind !== 'passage' ? ids : null;
	}

	/** The source slug of a note, if it's a source note. */
	sourceSlug(file: TFile | null): string | null {
		if (!file) return null;
		const slug = slugFromNotePath(file.path);
		const type = this.app.metadataCache.getFileCache(file)?.frontmatter?.type;
		return slug && type === 'source' ? slug : null;
	}

	isWebSource(file: TFile | null): boolean {
		return !!this.sourceSlug(file) && this.app.metadataCache.getFileCache(file!)?.frontmatter?.kind === 'web';
	}

	async run(label: string, start: () => Promise<Job>, openNote: boolean) {
		const notice = new Notice(`${label}: starting…`, 0);
		try {
			const job = await follow(await start(), {
				get: (path) => this.plugin.sidecar.get<Job>(path),
				onUpdate: (j) => notice.setMessage(progress(label, j)),
				onNote: (path) => openNote && this.open(path)
			});
			const { text, ok } = outcome(label, job);
			new Notice(text, ok ? 5000 : 10000);
		} catch (e) {
			new Notice(`${label} failed. ${(e as Error).message}`, 10000);
		} finally {
			notice.hide();
		}
	}

	/** Open a note the sidecar just wrote. Obsidian may not have seen the file yet, so wait a moment for it. */
	async open(path: string) {
		for (let i = 0; i < 40; i++) {
			const file = this.app.vault.getFileByPath(path);
			if (file) {
				await this.app.workspace.getLeaf(false).openFile(file);
				return;
			}
			await new Promise((r) => setTimeout(r, 100));
		}
	}
}

export class AddSourceModal extends Modal {
	private url = '';
	private video = '';

	constructor(app: App, private ingest: Ingest, private onWork?: () => void) {
		super(app);
	}

	onOpen() {
		const { contentEl } = this;
		this.setTitle('Add a source');

		new Setting(contentEl)
			.setName('Web page')
			.setDesc('Saved as one file, with its styles and images, so it stays readable if the page changes.')
			.addText((t) => {
				t.setPlaceholder('https://…').onChange((v) => (this.url = v.trim()));
				t.inputEl.type = 'url';
				t.inputEl.setAttr('aria-label', 'Web page address');
				t.inputEl.addEventListener('keydown', (e) => {
					if (e.key === 'Enter') this.submitUrl();
				});
				window.setTimeout(() => t.inputEl.focus(), 0);
			})
			.addButton((b) => b.setButtonText('Save page').setCta().onClick(() => this.submitUrl()));

		new Setting(contentEl)
			.setName('Video')
			.setDesc('A link to a video, downloaded with yt-dlp. The speech becomes a transcript with times, then a summary.')
			.addText((t) => {
				t.setPlaceholder('https://…').onChange((v) => (this.video = v.trim()));
				t.inputEl.type = 'url';
				t.inputEl.setAttr('aria-label', 'Video address');
				t.inputEl.addEventListener('keydown', (e) => {
					if (e.key === 'Enter') this.submitVideo();
				});
			})
			.addButton((b) => b.setButtonText('Add video').onClick(() => this.submitVideo()));

		const picker = contentEl.createEl('input', {
			attr: { type: 'file', multiple: '', accept: [...FILE_TYPES, ...MEDIA_TYPES].map((t) => `.${t}`).join(','), hidden: '' }
		});
		picker.addEventListener('change', () => this.submitFiles(Array.from(picker.files ?? [])));

		new Setting(contentEl)
			.setName('Files')
			.setDesc(`${FILE_TYPES.map((t) => t.toUpperCase()).join(', ')}. Video and audio: ${MEDIA_TYPES.map((t) => t.toUpperCase()).join(', ')}.`)
			.addButton((b) => b.setButtonText('Choose files…').onClick(() => picker.click()));

		if (this.onWork) {
			new Setting(contentEl)
				.setName('A work without a file')
				.setDesc('A print book, say. Add it by its details, then add passages from it.')
				.addButton((b) =>
					b.setButtonText('Add by details…').onClick(() => {
						this.close();
						this.onWork!();
					})
				);
		}

		const drop = contentEl.createDiv({ cls: 'zk-drop', text: 'Or drop files here' });
		drop.addEventListener('dragover', (e) => {
			e.preventDefault();
			drop.addClass('is-over');
		});
		drop.addEventListener('dragleave', () => drop.removeClass('is-over'));
		drop.addEventListener('drop', (e) => {
			e.preventDefault();
			drop.removeClass('is-over');
			this.submitFiles(Array.from(e.dataTransfer?.files ?? []));
		});
	}

	onClose() {
		this.contentEl.empty();
	}

	private submitUrl() {
		if (!/^https?:\/\/\S+$/i.test(this.url)) {
			new Notice('Enter a web address that starts with http:// or https://.');
			return;
		}
		this.close();
		// A YouTube link saved as a page would keep the player, not the talk.
		if (isVideoLink(this.url)) {
			new Notice('That link is a video, so it is added as one.');
			this.ingest.addVideo(this.url);
		} else {
			this.ingest.addUrl(this.url);
		}
	}

	private submitVideo() {
		if (!/^https?:\/\/\S+$/i.test(this.video)) {
			new Notice('Enter a video address that starts with http:// or https://.');
			return;
		}
		this.close();
		this.ingest.addVideo(this.video);
	}

	private async submitFiles(files: File[]) {
		const ok = files.filter((f) => isSourceFile(f.name));
		const skipped = files.length - ok.length;
		if (skipped) new Notice(`Skipped ${skipped} file${skipped > 1 ? 's' : ''} of a type sources don't support.`);
		if (!ok.length) return;
		this.close();
		this.ingest.addFiles(
			await Promise.all(
				ok.map(async (f) => {
					const path = isMediaFile(f.name) ? pathOf(f) : '';
					return path ? { name: f.name, path } : { name: f.name, data: await f.arrayBuffer() };
				})
			)
		);
	}
}
