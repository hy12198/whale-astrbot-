/** Minimal structural view of one durable session event (avoids a hard peer on dsh-session types). */
export interface SessionEventLike {
    seq: number;
    type: string;
    /** Untyped payload: the host's event-data unions have no index signature. */
    data?: unknown;
    /**
     * Epoch ms when the host logged the event (host SessionEvent.time —
     * verified against the dsh >= 0.1.5-rc SessionEvent declaration). Optional:
     * probes must degrade, not assume it.
     */
    time?: number;
}
/**
 * Structural view of the host Session's durable-log API (dsh >= 0.1.5-rc).
 * The host removed `Session.events`; reading it now yields nothing, which
 * silently disabled recall. This adapter therefore fails loud by name instead
 * of degrading to an empty log.
 */
export interface SessionLogLike {
    /** Full durable log in log order (`Session.snapshotEvents()`). */
    snapshotEvents?(fromSeq?: number, toSeqExclusive?: number): readonly SessionEventLike[];
}
/**
 * Snapshot a session's durable event log, or fail loud naming the missing
 * capability. Pass the Session object itself (never a detached method
 * reference): the host implementation reads its own state through `this`.
 */
export declare function sessionEvents(session: SessionLogLike): readonly SessionEventLike[];
export interface ArchivedWindow {
    index: number;
    startSeq: number;
    endSeq: number;
    shadowedSeqs: number[];
    shadowedTokenCount: number;
}
export interface EventHit {
    seq: number;
    type: string;
    preview: string;
}
/**
 * Text projection for one durable event. The host owns this mapping
 * (`extractSessionEventText`, the very function its own session search indexes
 * with: conversation events become plain text, tool-result blocks are recursed,
 * and request/step/header noise projects to the empty string). Reusing it keeps
 * archived recall identical to the host's view instead of a locally invented
 * JSON envelope.
 */
export declare function eventText(event: SessionEventLike): string;
/** Read-only recall facade over one session's durable event stream. */
export declare class SessionArchiveReader {
    private readonly events;
    private readonly maxOutputTokens;
    constructor(events: readonly SessionEventLike[], maxOutputTokens: number);
    private compactionEvents;
    /** One entry per completed rollover: the shadowed span it archived. */
    listWindows(): ArchivedWindow[];
    /** Project original events by seq (most useful: those inside shadowed spans). */
    readSeqs(seqs: number[]): string;
    /** Case-folded substring search over the whole stream; returns a compact hit list, never full bodies. */
    search(keyword: string, archivedOnly?: boolean): string;
    /** Total archived token mass across every rollover (budget telemetry). */
    archivedTokenCount(): number;
}
/**
 * The ctx_history action=list rendering. The sparsity note is load-bearing:
 * archived counts are CONTEXT-SURFACE events only (housekeeping markers like
 * step/turn/request never enter the model context, so they are never archived
 * either), and the range always ends one surface node short of the newest
 * message (retain-last). A reviewer reading "seqs 8–382 (95 events)" must not
 * infer dropped content or a mid-reply cut from the gap — both were observed
 * in a post-rollover audit that mis-reconstructed the switch point exactly
 * this way (session of 2026-09-16).
 */
export declare function renderWindowListing(windows: ArchivedWindow[]): string;
/** Shape of the ctx_history tool arguments. */
export interface HistoryArgs {
    action: 'list' | 'read' | 'search';
    seqs?: number[];
    keyword?: string;
    archivedOnly?: boolean;
}
