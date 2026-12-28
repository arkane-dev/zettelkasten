// Parts of a work as their own nodes: chapters, page ranges and passages.
// Also works with no file, such as a print book, added by their details.

import { App, MarkdownView, Modal, Notice, Setting, TFile } from 'obsidian';
import type Zettelkasten from './main';
import type { Job } from './jobs';
import { workSlugFromPath } from './notes';
import {
	Outline,
	PartSpec,
	WorkDetails,
	checkPages,
	depth,
	entryKey,
	filterEntries,
	pageOf,
	pagesLabel,
	partKey,
	specFor,
	splitAuthors,
	tidySelection
} from './partsmodel';

/** Past this many entries, the list starts at the top level only. */
const LONG_CONTENTS = 40;

export interface Passage {
	text: string;
	at: string;
}

/** Remembers the last text selected in a source, since opening the command palette clears the selection. */
export class SelectionMemory {
	private last: (Passage & { path: string; time: number }) | null = null;

	constructor(private app: App) {}

	/** Call on every selectionchange. */
	note() {
		const sel = window.getSelection();
		const text = sel?.toString() ?? '';
		const path = this.app.workspace.getActiveFile()?.path ?? '';
		if (!text.trim() || !workSlugFromPath(path)) return;
		const el = sel?.anchorNode instanceof Element ? sel.anchorNode : sel?.anchorNode?.parentElement ?? null;
		this.last = { text: tidySelection(text), at: pageOf(el), path, time: Date.now() };
	}

	/** The selection to make a part from: the editor's, else the one on screen, else the last one in this file. */
	get(): Passage | null {
		const file = this.app.workspace.getActiveFile();
		if (!file || !workSlugFromPath(file.path)) return null;
		const editor = this.app.workspace.getActiveViewOfType(MarkdownView)?.editor;
		const typed = editor?.getSelection() ?? '';
		if (typed.trim()) return { text: typed.trim(), at: '' };
		const sel = window.getSelection();
		if (sel && sel.toString().trim()) {
			const el = sel.anchorNode instanceof Element ? sel.anchorNode : sel.anchorNode?.parentElement ?? null;
			return { text: tidySelection(sel.toString()), at: pageOf(el) };
		}
		const last = this.last;
		return last && last.path === file.path && Date.now() - last.time < 10 * 60_000 ? { text: last.text, at: last.at } : null;
	}
}

export function registerParts(plugin: Zettelkasten) {
	const { app } = plugin;
	const memory = new SelectionMemory(app);
	plugin.registerDomEvent(document, 'selectionchange', () => memory.note());
	const activeSlug = () => {
		const f = app.workspace.getActiveFile();
		return f ? workSlugFromPath(f.path) : null;
	};

	plugin.addCommand({
		id: 'add-parts',
		name: 'Add parts of this work',
		checkCallback: (checking) => {
			const slug = activeSlug();
			if (!slug) return false;
			if (!checking) new PartsModal(plugin, slug).open();
			return true;
		}
	});
	plugin.addCommand({
		id: 'part-from-selection',
		name: 'Make a node from the selection',
		checkCallback: (checking) => {
			const slug = activeSlug();
			if (!slug) return false;
			const passage = memory.get();
			if (!passage) return false;
			if (!checking) new PartsModal(plugin, slug, passage).open();
			return true;
		}
	});
	plugin.addCommand({ id: 'add-work', name: 'Add a work without a file', callback: () => new WorkModal(plugin).open() });

	plugin.registerEvent(
		app.workspace.on('editor-menu', (menu, editor, view) => {
			const slug = view.file ? workSlugFromPath(view.file.path) : null;
			const text = editor.getSelection().trim();
			if (!slug || !text) return;
			menu.addItem((item) =>
				item
					.setTitle('Make a node from the selection')
					.setIcon('git-branch-plus')
					.onClick(() => new PartsModal(plugin, slug, { text, at: '' }).open())
			);
		})
	);
	plugin.registerEvent(
		app.workspace.on('file-menu', (menu, file) => {
			if (!(file instanceof TFile) || file.extension !== 'md') return;
			const slug = workSlugFromPath(file.path);
			if (!slug || app.metadataCache.getFileCache(file)?.frontmatter?.type !== 'source') return;
			menu.addItem((item) =>
				item
					.setTitle('Add parts of this work')
					.setIcon('git-branch-plus')
					.onClick(() => new PartsModal(plugin, slug).open())
			);
		})
	);
}

export class PartsModal extends Modal {
	private outline: Outline | null = null;
	private chosen = new Set<number>();
	private filter = '';
	private topOnly = false;

	constructor(private plugin: Zettelkasten, private slug: string, private passage?: Passage) {
		super(plugin.app);
	}

	async onOpen() {
		this.setTitle(this.passage ? 'Make a node from the selection' : 'Add parts of this work');
		this.contentEl.addClass('zk-parts');
		this.contentEl.createEl('p', { text: 'Loading the contents…', cls: 'zk-muted' });
		try {
			this.outline = await this.plugin.sidecar.get<Outline>(`/sources/${encodeURIComponent(this.slug)}/outline`);
		} catch (e) {
			this.contentEl.empty();
			this.contentEl.createEl('p', { text: `Could not read this work. ${(e as Error).message}`, cls: 'zk-error' });
			return;
		}
		this.topOnly = this.outline.entries.length > LONG_CONTENTS && depth(this.outline.entries) > 1;
		this.render();
	}

	onClose() {
		this.contentEl.empty();
	}

	private render() {
		const o = this.outline!;
		const el = this.contentEl;
		el.empty();
		el.createEl('p', { text: `Each part becomes its own node in the graph and links back to “${o.title}”.` });
		if (this.passage) {
			this.passageForm(el, o);
			return;
		}
		this.existing(el, o);
		this.inGraph(el, o);
		if (o.error) el.createEl('p', { text: o.error, cls: 'zk-error' });
		if (o.entries.length) this.contents(el, o);
		if (o.kind === 'pdf') this.pagesForm(el, o);
		this.passageForm(el, o);
	}

	private existing(el: HTMLElement, o: Outline) {
		if (!o.parts.length) return;
		const box = el.createEl('details', { cls: 'zk-parts-existing' });
		box.createEl('summary', { text: `Parts so far (${o.parts.length})` });
		const ul = box.createEl('ul');
		for (const p of o.parts) {
			const where = p.pages ? ` (pages ${p.pages})` : p.at ? ` (${p.at})` : '';
			const li = ul.createEl('li');
			const a = li.createEl('a', { text: p.title, href: '#', cls: 'internal-link' });
			a.onclick = (e) => {
				e.preventDefault();
				this.close();
				void this.plugin.ingest.open(p.note);
			};
			li.appendText(where);
		}
	}

	private inGraph(el: HTMLElement, o: Outline) {
		const file = this.app.vault.getFileByPath(o.note);
		if (!file) return;
		const now = this.app.metadataCache.getFileCache(file)?.frontmatter?.in_graph;
		new Setting(el)
			.setName('Whole work in the graph too')
			.setDesc('Off once a work has parts, so its text isn’t counted twice. The work’s note always lists its parts.')
			.addToggle((t) => {
				t.setValue(now !== false).onChange((v) =>
					this.app.fileManager.processFrontMatter(file, (fm) => {
						fm.in_graph = v;
					})
				);
				t.toggleEl.querySelector('input')?.setAttr('aria-label', 'Whole work in the graph too');
			});
	}

	private contents(el: HTMLElement, o: Outline) {
		el.createEl('h3', { text: 'From the contents', attr: { id: 'zk-parts-contents' } });
		const added = new Set(o.parts.map(partKey).filter(Boolean));
		const controls = el.createDiv({ cls: 'zk-parts-controls' });
		const search = controls.createEl('input', {
			attr: { type: 'search', placeholder: 'Filter the contents', 'aria-label': 'Filter the contents' }
		});
		search.value = this.filter;
		const levels = depth(o.entries) > 1;
		let top: HTMLInputElement | null = null;
		if (levels) {
			const lab = controls.createEl('label', { cls: 'zk-parts-top' });
			top = lab.createEl('input', { attr: { type: 'checkbox' } });
			top.checked = this.topOnly;
			lab.appendText(' Top level only');
		}
		const list = el.createDiv({ cls: 'zk-parts-list', attr: { role: 'group', 'aria-labelledby': 'zk-parts-contents' } });
		const button = el.createEl('button', { cls: 'mod-cta' });
		const refresh = () => {
			button.setText(this.chosen.size ? `Add ${this.chosen.size} ${this.chosen.size === 1 ? 'part' : 'parts'}` : 'Choose parts above');
			button.disabled = !this.chosen.size;
		};
		const draw = () => {
			list.empty();
			const shown = filterEntries(o.entries, this.filter).filter((i) => !this.topOnly || o.entries[i].level === 1);
			if (!shown.length) list.createEl('p', { text: 'Nothing matches.', cls: 'zk-muted' });
			for (const i of shown) {
				const e = o.entries[i];
				const done = added.has(entryKey(e));
				const row = list.createEl('label', { cls: 'zk-parts-row' });
				row.style.setProperty('--zk-level', String(this.topOnly ? 0 : e.level - 1));
				const box = row.createEl('input', { attr: { type: 'checkbox' } });
				box.checked = done || this.chosen.has(i);
				box.disabled = done;
				box.onchange = () => {
					if (box.checked) this.chosen.add(i);
					else this.chosen.delete(i);
					refresh();
				};
				const label = row.createSpan({ text: e.title, cls: 'zk-parts-title' });
				const note = [pagesLabel(e.start, e.end), done ? 'added' : ''].filter(Boolean).join(', ');
				if (note) label.createSpan({ text: ` · ${note}`, cls: 'zk-muted' });
			}
		};
		search.oninput = () => {
			this.filter = search.value;
			draw();
		};
		if (top) {
			top.onchange = () => {
				this.topOnly = top!.checked;
				draw();
			};
		}
		button.onclick = () => this.submit([...this.chosen].sort((a, b) => a - b).map((i) => specFor(o.entries[i])));
		draw();
		refresh();
	}

	private pagesForm(el: HTMLElement, o: Outline) {
		el.createEl('h3', { text: 'A page range' });
		let title = '';
		let first = '';
		let last = '';
		new Setting(el).setName('Title').addText((t) => {
			t.setPlaceholder('Chapter 3: Sauces').onChange((v) => (title = v));
			t.inputEl.setAttr('aria-label', 'Title of the page range');
		});
		const pageField = (name: string, set: (v: string) => void) =>
			new Setting(el).setName(name).addText((t) => {
				t.onChange(set);
				t.inputEl.type = 'number';
				t.inputEl.min = '1';
				if (o.pages) t.inputEl.max = String(o.pages);
				t.inputEl.setAttr('aria-label', name);
			});
		pageField('First page', (v) => (first = v)).setDesc(
			o.pages ? `This PDF has ${o.pages} pages. Use the PDF’s own page numbers, from 1.` : ''
		);
		pageField('Last page', (v) => (last = v)).setDesc('Leave it empty for one page.');
		const row = el.createDiv({ cls: 'modal-button-container' });
		row.createEl('button', { text: 'Add pages' }).onclick = () => {
			const pages = checkPages(first, last, o.pages);
			if (typeof pages === 'string') {
				new Notice(pages);
				return;
			}
			this.submit([{ title: title.trim() || pagesLabel(pages[0], pages[1]).replace(/^p/, 'P'), pages }]);
		};
	}

	private passageForm(el: HTMLElement, o: Outline) {
		el.createEl('h3', { text: this.passage ? 'The passage' : 'A passage' });
		let title = '';
		let at = this.passage?.at ?? '';
		let text = this.passage?.text ?? '';
		new Setting(el)
			.setName('Title')
			.setDesc('Leave it empty to use the first words.')
			.addText((t) => {
				t.onChange((v) => (title = v));
				t.inputEl.setAttr('aria-label', 'Title of the passage');
			});
		new Setting(el)
			.setName('Where it is')
			.setDesc(o.kind === 'book' ? 'A page number or any label, such as p. 112.' : 'Optional. A page, section or time.')
			.addText((t) => {
				t.setPlaceholder('p. 112').setValue(at).onChange((v) => (at = v));
				t.inputEl.setAttr('aria-label', 'Where the passage is');
			});
		const area = el.createEl('textarea', {
			cls: 'zk-parts-text',
			attr: { rows: '6', 'aria-label': 'Passage text', placeholder: 'Paste or type the passage.' }
		});
		area.value = text;
		area.oninput = () => (text = area.value);
		const row = el.createDiv({ cls: 'modal-button-container' });
		row.createEl('button', { text: 'Add passage', cls: this.passage ? 'mod-cta' : '' }).onclick = () => {
			if (!text.trim()) {
				new Notice('Paste or type the passage first.');
				return;
			}
			this.submit([{ title: title.trim(), text: text.trim(), at: at.trim() }]);
		};
		if (this.passage) window.setTimeout(() => area.focus(), 0);
	}

	private submit(parts: PartSpec[]) {
		if (!parts.length) return;
		this.close();
		const label = parts.length === 1 ? `“${parts[0].title || 'Passage'}”` : `${parts.length} parts`;
		void this.plugin.ingest.run(
			label,
			() => this.plugin.sidecar.post<Job>(`/sources/${encodeURIComponent(this.slug)}/parts`, { parts }),
			parts.length === 1
		);
	}
}

export class WorkModal extends Modal {
	private d: WorkDetails = { kind: 'book', title: '', authors: [] };
	private fields: Record<string, { setValue(v: string): unknown }> = {};

	constructor(private plugin: Zettelkasten) {
		super(plugin.app);
	}

	onOpen() {
		const el = this.contentEl;
		this.setTitle('Add a work without a file');
		el.createEl('p', {
			text: 'For a print book, or anything you don’t have as a file. It gets a note with its details. Then add passages from it, each its own node.'
		});
		new Setting(el).setName('Type').addDropdown((dd) => {
			dd.addOptions({ book: 'Book', article: 'Article', other: 'Other' })
				.setValue('book')
				.onChange((v) => (this.d.kind = v as WorkDetails['kind']));
			dd.selectEl.setAttr('aria-label', 'Type');
		});
		const look = new Setting(el).setName('ISBN or DOI').setDesc('Look up fills in the rest from Open Library or Crossref.');
		let id = '';
		look.addText((t) => {
			t.setPlaceholder('978-1-4088-9396-6 or 10.1234/abc').onChange((v) => (id = v.trim()));
			t.inputEl.setAttr('aria-label', 'ISBN or DOI');
		});
		look.addButton((b) => b.setButtonText('Look up').onClick(() => this.lookUp(id, b.buttonEl)));
		this.text(el, 'title', 'Title', '');
		const authors = new Setting(el).setName('Authors').setDesc('One per line.');
		authors.addTextArea((t) => {
			t.onChange((v) => (this.d.authors = splitAuthors(v)));
			t.inputEl.rows = 2;
			t.inputEl.setAttr('aria-label', 'Authors');
			this.fields.authors = { setValue: (v: string) => t.setValue(v) };
		});
		this.text(el, 'year', 'Year', '2019');
		this.text(el, 'publisher', 'Publisher', '');
		const row = el.createDiv({ cls: 'modal-button-container' });
		row.createEl('button', { text: 'Add work', cls: 'mod-cta' }).onclick = () => this.submit(id);
		row.createEl('button', { text: 'Cancel' }).onclick = () => this.close();
	}

	onClose() {
		this.contentEl.empty();
	}

	private text(el: HTMLElement, key: 'title' | 'year' | 'publisher', name: string, placeholder: string) {
		new Setting(el).setName(name).addText((t) => {
			t.setPlaceholder(placeholder).onChange((v) => (this.d[key] = v.trim()));
			t.inputEl.setAttr('aria-label', name);
			this.fields[key] = t;
		});
	}

	private async lookUp(id: string, button: HTMLButtonElement) {
		if (!id) {
			new Notice('Enter an ISBN or a DOI first.');
			return;
		}
		const q = /^(10\.|https?:\/\/(dx\.)?doi\.org\/|doi:)/i.test(id) ? `doi=${encodeURIComponent(id)}` : `isbn=${encodeURIComponent(id)}`;
		button.disabled = true;
		button.setText('Looking up…');
		try {
			const got = await this.plugin.sidecar.get<Partial<WorkDetails>>(`/lookup?${q}`);
			Object.assign(this.d, got);
			for (const key of ['title', 'year', 'publisher'] as const) if (got[key]) this.fields[key].setValue(got[key]!);
			if (got.authors?.length) this.fields.authors.setValue(got.authors.join('\n'));
			new Notice(`Found “${got.title}”.`);
		} catch (e) {
			new Notice(`Nothing found. ${(e as Error).message}`, 8000);
		} finally {
			button.disabled = false;
			button.setText('Look up');
		}
	}

	private async submit(id: string) {
		if (!this.d.title) {
			new Notice('A work needs a title.');
			return;
		}
		const body: WorkDetails = { ...this.d };
		if (id && !body.isbn && !body.doi) {
			if (/^(10\.|https?:\/\/(dx\.)?doi\.org\/|doi:)/i.test(id)) body.doi = id;
			else body.isbn = id;
		}
		try {
			const made = await this.plugin.sidecar.post<{ slug: string; note: string }>('/works', body);
			this.close();
			await this.plugin.ingest.open(made.note);
			new PartsModal(this.plugin, made.slug).open();
		} catch (e) {
			new Notice(`Could not add the work. ${(e as Error).message}`, 8000);
		}
	}
}
