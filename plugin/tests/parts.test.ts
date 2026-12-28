import { describe, expect, it } from 'vitest';
import { isSourceFile, outcome } from '../src/jobs';
import { partFromNotePath, workSlugFromPath } from '../src/notes';
import {
	OutlineEntry,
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
} from '../src/partsmodel';

describe('parts', () => {
	it.each([
		['Sources/wok/Wok.md', 'wok'],
		['Sources/wok/original.pdf', 'wok'],
		['Sources/wok/parts/rice/Rice.md', 'wok'],
		['Sources/wok', null],
		['Ideas/Wok.md', null]
	])('workSlugFromPath(%j)', (path, slug) => expect(workSlugFromPath(path)).toBe(slug));

	it.each([
		['Sources/wok/parts/rice/Rice.md', ['wok', 'rice']],
		['Sources/wok/parts/rice/content.md', null],
		['Sources/wok/Wok.md', null]
	])('partFromNotePath(%j)', (path, ids) => expect(partFromNotePath(path)).toEqual(ids));

	it('labels pages', () => {
		expect(pagesLabel(4, 6)).toBe('pages 4 to 6');
		expect(pagesLabel(3, 3)).toBe('page 3');
		expect(pagesLabel()).toBe('');
	});

	it('matches entries to the parts already made', () => {
		const pdf: OutlineEntry = { title: 'Rice', level: 1, start: 4, end: 6 };
		const one: OutlineEntry = { title: 'Sauce', level: 1, start: 3, end: 3 };
		const epub: OutlineEntry = { title: 'Heat', level: 1, ref: 'toc:0' };
		expect(entryKey(pdf)).toBe(partKey({ title: 'x', note: 'n', pages: '4-6' }));
		expect(entryKey(one)).toBe(partKey({ title: 'x', note: 'n', pages: '3' }));
		expect(entryKey(epub)).toBe(partKey({ title: 'x', note: 'n', ref: 'toc:0' }));
		expect(partKey({ title: 'quote', note: 'n', at: 'p. 4' })).toBe('');
		expect(specFor(pdf)).toEqual({ title: 'Rice', pages: [4, 6] });
		expect(specFor(epub)).toEqual({ title: 'Heat', ref: 'toc:0' });
	});

	it('filters and measures the contents', () => {
		const entries: OutlineEntry[] = [
			{ title: 'Chapter 1. First Programs', level: 1 },
			{ title: 'Thinking in CUDA', level: 2 },
			{ title: 'Chapter 2. Memory', level: 1 }
		];
		expect(filterEntries(entries, 'chapter programs')).toEqual([0]);
		expect(filterEntries(entries, '')).toEqual([0, 1, 2]);
		expect(depth(entries)).toBe(2);
	});

	it('checks page ranges', () => {
		expect(checkPages('4', '6', 10)).toEqual([4, 6]);
		expect(checkPages('5', '', 10)).toEqual([5, 5]);
		expect(checkPages('6', '4')).toBe('The last page comes before the first.');
		expect(checkPages('4', '12', 10)).toBe('This PDF has 10 pages.');
		expect(checkPages('0', '1')).toBe('Enter whole page numbers, from 1.');
		expect(checkPages('a', '')).toBe('Enter whole page numbers, from 1.');
	});

	it('splits authors', () => {
		expect(splitAuthors('Fuchsia Dunlop\n Jane Doe ;Wu Lin\n\n')).toEqual(['Fuchsia Dunlop', 'Jane Doe', 'Wu Lin']);
	});

	it('finds the page of a selection', () => {
		const el = { closest: () => ({ getAttribute: () => '45' }) };
		expect(pageOf(el)).toBe('p. 45');
		expect(pageOf({ closest: () => null })).toBe('');
		expect(pageOf(null)).toBe('');
	});

	it('tidies text selected in a PDF', () => {
		expect(tidySelection('Mapo tofu should be numb-\ning, hot and\nfragrant.\n\nNext para.  ')).toBe(
			'Mapo tofu should be numbing, hot and fragrant.\n\nNext para.'
		);
	});

	it('accepts EPUB books and reports added parts', () => {
		expect(isSourceFile('book.epub')).toBe(true);
		const job = { id: 'j', action: 'add-parts', state: 'done', step: '', note: null, duplicate: false, unchanged: false, warning: '', error: '' } as const;
		expect(outcome('2 parts', job)).toEqual({ text: '2 parts added.', ok: true });
	});
});
