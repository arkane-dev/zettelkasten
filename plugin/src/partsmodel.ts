// Parts of a work: what the sidecar sends, and the small decisions the dialogs make.
// No Obsidian imports, so it runs under vitest.

export interface OutlineEntry {
	title: string;
	level: number;
	/** 'toc:<n>' for an EPUB entry, 'h:<n>' for a heading. */
	ref?: string;
	start?: number;
	end?: number;
}

export interface PartInfo {
	title: string;
	note: string;
	kind?: string;
	pages?: string;
	ref?: string;
	at?: string;
}

export interface Outline {
	slug: string;
	title: string;
	kind: string | null;
	note: string;
	pages?: number;
	entries: OutlineEntry[];
	parts: PartInfo[];
	error: string;
}

export interface PartSpec {
	title?: string;
	pages?: [number, number];
	ref?: string;
	text?: string;
	at?: string;
}

export interface WorkDetails {
	kind?: 'book' | 'article' | 'other';
	title: string;
	authors: string[];
	year?: string;
	publisher?: string;
	isbn?: string;
	doi?: string;
}

/** "pages 4 to 6", "page 3", or nothing. */
export function pagesLabel(start?: number, end?: number): string {
	if (!start) return '';
	return !end || end === start ? `page ${start}` : `pages ${start} to ${end}`;
}

/** The key that says an entry is already a part: its pages or its ref, as the sidecar stores them. */
export function entryKey(e: OutlineEntry): string {
	if (e.ref) return `ref:${e.ref}`;
	if (e.start) return `pages:${e.start === e.end || !e.end ? e.start : `${e.start}-${e.end}`}`;
	return '';
}

export function partKey(p: PartInfo): string {
	if (p.ref) return `ref:${p.ref}`;
	if (p.pages) return `pages:${p.pages}`;
	return '';
}

export function specFor(e: OutlineEntry): PartSpec {
	if (e.ref) return { title: e.title, ref: e.ref };
	return { title: e.title, pages: [e.start!, e.end ?? e.start!] };
}

/** Entries whose title holds every word of the filter, in any order. */
export function filterEntries(entries: OutlineEntry[], filter: string): number[] {
	const words = filter.toLowerCase().split(/\s+/).filter(Boolean);
	const out: number[] = [];
	entries.forEach((e, i) => {
		const t = e.title.toLowerCase();
		if (words.every((w) => t.includes(w))) out.push(i);
	});
	return out;
}

/** How deep the contents go, so the dialog can offer "top level only". */
export function depth(entries: OutlineEntry[]): number {
	return entries.reduce((d, e) => Math.max(d, e.level), 0);
}

/** "Fuchsia Dunlop; Jane Doe" or one name per line → names. */
export function splitAuthors(text: string): string[] {
	return text
		.split(/\n|;/)
		.map((s) => s.trim())
		.filter(Boolean);
}

/** A page range typed by hand. Returns an error to show, or the range. */
export function checkPages(first: string, last: string, total?: number): [number, number] | string {
	const a = Number(first.trim());
	const b = last.trim() ? Number(last.trim()) : a;
	if (!Number.isInteger(a) || !Number.isInteger(b) || a < 1) return 'Enter whole page numbers, from 1.';
	if (b < a) return 'The last page comes before the first.';
	if (total && b > total) return `This PDF has ${total} pages.`;
	return [a, b];
}

/** The page a selection in Obsidian's PDF view is on, from the page element's data attribute. */
export function pageOf(el: { closest(sel: string): { getAttribute(name: string): string | null } | null } | null): string {
	const n = el?.closest('[data-page-number]')?.getAttribute('data-page-number');
	return n ? `p. ${n}` : '';
}

/** Selected text, tidied: PDF text layers break lines mid-sentence and add spaces. */
export function tidySelection(text: string): string {
	return text
		.replace(/\r\n?/g, '\n')
		.replace(/[ \t]+\n/g, '\n')
		.replace(/(\S)-\n(\p{Ll})/gu, '$1$2')
		.replace(/([^\n])\n(?!\n)/g, '$1 ')
		.replace(/[ \t]{2,}/g, ' ')
		.trim();
}
