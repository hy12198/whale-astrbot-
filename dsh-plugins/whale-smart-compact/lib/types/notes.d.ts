/** Make a session id safe to embed in a filesystem path. */
export declare function sanitizeSessionId(sessionId: string): string;
export interface NoteSegment {
    index: number;
    title: string;
    writtenAt: string;
    text: string;
}
/** Split canonical notes markdown into ordered segments. */
export declare function parseSegments(markdown: string): NoteSegment[];
/** Append-only store behind one canonical markdown file per session. */
export declare class NotesStore {
    private readonly root;
    constructor(root: string);
    private fileFor;
    private readRaw;
    /** Replace the whole notes file atomically (temp file + rename). */
    write(sessionId: string, content: string): Promise<void>;
    /** Append one titled segment; indices continue from the existing tail. */
    append(sessionId: string, title: string, content: string): Promise<number>;
    /** Read all notes, or one segment by 1-based index. */
    read(sessionId: string, segmentIndex: number | undefined, maxTokens: number): Promise<string>;
    /** Whether the session has any notes on disk (handoff-anchor honesty probe). */
    hasNotes(sessionId: string): Promise<boolean>;
    /**
     * Epoch ms of the newest segment's header stamp (each append records an ISO
     * stamp in-band), or null when there are no parseable segments. This is the
     * freshness anchor for the stale-notes gate (Incident 2026-09-29: the
     * anchor vouched for notes that predated the session's latest work by a day).
     */
    lastWrittenAtMs(sessionId: string): Promise<number | null>;
    /** Case-folded substring search across segments; returns segment headers plus matching lines. */
    search(sessionId: string, keyword: string, maxTokens: number): Promise<string>;
    /** Estimated token size of the whole notes file (budget telemetry). */
    estimateSizeTokens(sessionId: string): Promise<number>;
}
/** Shape of the ctx_notes tool arguments. */
export interface NotesArgs {
    action: 'write' | 'append' | 'read' | 'search' | 'list';
    content?: string;
    title?: string;
    segment?: number;
    keyword?: string;
}
