/**
 * Button availability state — "would a click right now actually commit?"
 *
 * The composer button's disabled state is semantic, not cosmetic. The engine's
 * own invariant (dsh-compaction-basic) is: the framed handoff checkpoint must
 * price STRICTLY SMALLER than the shadowed content — otherwise the transaction
 * aborts with "summary is not smaller than the shadowed content" and the user
 * sees a red no-op receipt (observed on a freshly rolled window: the fixed
 * template priced >= the few tokens of new content). The probe therefore
 * mirrors that exact comparison using the same token meter the engine uses,
 * plus the same retain=0 range the manual path selects. The client half reads
 * the verdict through one exact HTTP route served over the profile's loopback
 * web server; the payload carries window counters only — never content.
 *
 * @module dsh-smart-compact/state
 */
import type { IncomingMessage, ServerResponse } from 'node:http';
import { type SessionEventLike } from './history.js';
/** One session's last measurement, as mirrored into engine-state.json. */
export interface SessionMeasure {
    at: string;
    totalTokens?: number;
    contextWindow?: number;
    thresholdTokens?: number;
    usableWindow?: number;
    /** Why the automatic band skipped (below threshold / anti-churn floor). */
    skipReason?: string;
    /** Why a switch that should have committed refused. */
    refusal?: string;
}
/** How many sessions the ledger keeps (newest last). */
export declare const SESSION_LEDGER_LIMIT = 8;
/**
 * Merge one session's measurement into the bounded ledger.
 *
 * The state file used to carry a single global lastMeasure/lastSkip slot, so
 * whichever session wrote last erased every other session's evidence — on
 * 2026-11-03 the android-pane session's 40 silent pressure evaluations were
 * unrecoverable for exactly that reason. Newest entry stays last, oldest drop.
 */
export declare function mergeSessionLedger(existing: Record<string, SessionMeasure> | undefined, sessionId: string, patch: Partial<SessionMeasure> & {
    at: string;
}, limit?: number): Record<string, SessionMeasure>;
export interface WindowAvailability {
    /** Live window number (windows start at #1; ctx_history's "live window" numbering). */
    windowNo: number;
    /** Whether a /smart-compact click right now has anything useful to archive. */
    archivable: boolean;
}
/** Priced surface node as produced by the token meter's measure(). */
export interface PricedNodeLike {
    seq: number;
    tokens: number;
}
/**
 * The framed-checkpoint token cost, estimated once: the checkpoint is a user
 * message with three text blocks (preamble+open tag, our fixed handoff
 * template, close tag) priced by the host meter, plus a safety margin so the
 * probe errs toward "inert" — a wrongly enabled click buys a red receipt,
 * a wrongly disabled click costs nothing (the command stays available).
 */
export declare function framedCheckpointTokenEstimate(estimateMessage?: (message: unknown) => number): number;
/**
 * Compute button availability from the durable event stream plus the SAME
 * priced surface measurement the engine's manual path selects with. The
 * manual path selects retain=0, and its range ALWAYS ends one node short of
 * the newest surface node (selectCompactableRange's keepFromIdx lands on the
 * last index, then ends at keepFromIdx-1) — the newest message is never
 * shadowed. A click is useful exactly when that range's token mass exceeds
 * the framed checkpoint estimate (the engine refuses at >=; observed live:
 * "215 estimated framed tokens >= 193" → three red no-op receipts). A null
 * measurement (meter unavailable) degrades to the old text-presence
 * heuristic, which fails open.
 */
export declare function windowAvailability(events: readonly SessionEventLike[], pricedNodes: readonly PricedNodeLike[] | null, framedTemplateTokens?: number): WindowAvailability;
/** Narrow face of the profile web server the route registers against. */
export interface WebServerFace {
    register(route: {
        kind: 'exact' | 'prefix';
        path: string;
        handler: (req: IncomingMessage, res: ServerResponse) => void | Promise<void>;
    }): () => void;
}
export interface StateRouteDeps {
    /** False = the compaction slot is foreign-owned; a click can only error. */
    engineMounted: boolean;
    /** Owner name surfaced to the user when engineMounted is false. */
    slotHolder?: string;
    logger: {
        info(msg: string): void;
        warn(msg: string): void;
        debug(msg: string): void;
    };
}
/** The one route path; the client fetches it same-origin. */
export declare const STATE_ROUTE = "/dsh-smart-compact/state";
/**
 * Serve GET /dsh-smart-compact/state?sessionId=... with a JSON body
 * { ok, engineMounted, windowNo, archivable }.
 *
 * Registered only when the profile actually carries a webServer service
 * (headless profiles have none — the client then never gets state and fails
 * open to the always-clickable behavior). The registration rides ctx.effect,
 * so plugin unload removes the route with the fiber (no hot-reload residue).
 */
export declare function registerStateRoute(ctx: object, deps: StateRouteDeps): void;
