/**
 * RolloverCompactionEngine — the Codex-style "hard window switch".
 *
 * Extends the official BasicCompactionEngine and overrides exactly two hooks:
 *  - summarize(): returns a fixed structured handoff template — ZERO model
 *    calls (basic's regionDependencies dispatches to this.summarize).
 *  - compactIfNeeded(): three-band policy — quiet below the threshold, a
 *    wrap-up grace band (write ctx_notes) between threshold and threshold +
 *    fallbackBufferTokens, forced rollover above; plus new_context consumption.
 * Registration (agent/pre-step, agent/request-error) and the whole durable
 * compaction transaction (compaction/start|summary|end, tool-pairing balance)
 * are inherited from basic and dispatch dynamically to these overrides.
 * @module dsh-smart-compact/rollover
 */
import { BasicCompactionEngine } from '@deepseek-ai/dsh-compaction-basic';
import type { ContentBlock } from '@deepseek-ai/dsh-llm';
import { type AgentLike, type CtxLike } from './budget.js';
import { type SessionEventLike, type SessionLogLike } from './history.js';
import { type PendingRollover } from './new-context.js';
export interface RolloverEngineConfig {
    thresholdRatio: number;
    /** Per-provider threshold resolver; absent = thresholdRatio for every provider. */
    thresholdFor?: (provider: string) => number;
    fallbackBufferTokens: number;
    /**
     * Anti-churn floor in tokens: an automatic switch is refused until at least
     * this many tokens were added since the previous switch. Absent/0 = no guard.
     */
    minAddedTokens?: number;
    auto: boolean;
    logger: {
        info(msg: string): void;
        warn(msg: string): void;
        debug(msg: string): void;
    };
    /** Called after each successful rollover (ops observability). */
    onRollover?: (info: {
        generation: number;
        trigger: string;
    }) => void;
    /** Called when a forced rollover cannot run (ops observability for the "never silently swallowed" contract). */
    onRolloverRefused?: (info: {
        reason: string;
        sessionId: string;
    }) => void;
    /** Called when budget measurement fails repeatedly (degraded visibility). */
    onBudgetDegraded?: (consecutiveFailures: number) => void;
    /** Observability: every automatic-band threshold evaluation, with the measured numbers. */
    onEvaluate?: (info: {
        trigger: string;
        sessionId: string;
        provider: string;
        model?: string;
        totalTokens: number;
        contextWindow: number;
        thresholdTokens: number;
        completionReserve: number;
        usableWindow: number;
    }) => void;
    /** Observability: the automatic band declined to switch, with the reason. */
    onSkip?: (info: {
        trigger: string;
        sessionId: string;
        provider: string;
        model?: string;
        reason: string;
        totalTokens: number;
        contextWindow: number;
        thresholdTokens: number;
        completionReserve: number;
        usableWindow: number;
    }) => void;
    /**
     * Observability: a compaction this engine did not author was committed in the
     * session (the official summary engine won the race). Never silent — that is
     * exactly the "is it even working?" blind spot this hook exists to close.
     */
    onForeignCompaction?: (info: {
        count: number;
        at: number | null;
        snippet: string;
        /** True when this observation armed the forced fallback rollover. */
        insuranceArmed?: boolean;
    }) => void;
    /**
     * Notes-presence probe for the handoff anchor (advisory honesty): when it
     * definitively returns false, summarize() stops claiming the notes channel
     * holds the handoff (observed: a manual rollover of a session that never
     * wrote ctx_notes pointed the next window at an empty channel). Absent,
     * throwing, or true = keep the notes-first anchor.
     */
    hasNotes?: (sessionId: string) => Promise<boolean>;
    /**
     * Epoch ms of the newest notes write (in-band segment stamp), or null when
     * absent/unparseable. Feeds the stale-notes gate: when timestamped window
     * activity postdates the notes, summarize() stops vouching for them and says
     * so loudly. Absent, throwing, or null = freshness unknown = classic anchor.
     */
    lastNoteWrittenAt?: (sessionId: string) => Promise<number | null>;
}
interface BasicEngineConfigInput {
    thresholdRatio?: number;
    retainRatio?: number;
    retainTokens?: number;
    auto?: boolean;
    [key: string]: unknown;
}
/** Number of completed rollovers recorded in a session log (window generation). */
export declare function windowGeneration(events: ReadonlyArray<{
    type: string;
}> | undefined): number;
/** Hard char cap for each derived orientation line (the probe prices this worst case). */
export declare const HANDOFF_LINE_MAX = 80;
/**
 * Mechanically derived task orientation for the handoff anchor. The anchor
 * used to be task-blind: continuation succeeded only when the cut happened to
 * land after the task finished (observed on 2026-09-16 — the next
 * window had to guess what the session was even about). Both lines are pure
 * projections of the durable log, so they cost zero model calls.
 */
export interface HandoffContext {
    /** Session task, from the latest session/title event. */
    task: string;
    /** The last thing that happened, from the newest content event (first line only). */
    last: string;
    /** Optional mechanical tail of tool activity after the last notes write (stale-notes anchor only). */
    recent?: string;
}
/** Hard char cap for one recent-activity entry (tool name + clock, ASCII). */
export declare const ACTIVITY_ENTRY_MAX = 32;
/** Max entries in the mechanical recent-activity tail. */
export declare const RECENT_ACTIVITY_MAX = 3;
/**
 * Mechanical freshness verdict for the handoff notes (zero model calls).
 * Incident 2026-09-29: the anchor told the next window to trust ctx_notes
 * while the notes predated the session's latest work (the actual commit, the
 * STATE persist) by ~27 hours — presence was checked, freshness never was.
 */
export interface NotesFreshness {
    /** True when verifiable window activity happened after the last notes write. */
    stale: boolean;
    /** Content events with a verified later timestamp than the last notes write. */
    eventsAfter: number;
    /** Newest timestamped content-event time (ms), when any exist. */
    lastActivityAtMs: number | null;
}
/**
 * Compare the last notes write against the durable log. Any timestamped
 * content event strictly after the note makes the notes stale. Events without
 * a timestamp stop the tail scan: they cannot prove staleness, and the anchor
 * must never claim a verdict it cannot prove (same honesty contract as
 * notesPresent — a probe of any shape degrades, it never invents).
 */
export declare function deriveNotesFreshness(events: ReadonlyArray<SessionEventLike>, lastNoteWrittenAtMs: number | null): NotesFreshness;
/**
 * Mechanically list the newest tool invocations after a point in time, for the
 * stale-notes anchor: even when the model skipped the notes, the next window
 * must SEE that work happened after they were written. Tool names and times
 * only — never arguments or results, which can carry user content.
 */
export declare function deriveRecentActivity(events: ReadonlyArray<SessionEventLike>, afterMs: number | null, max?: number): string;
/**
 * Derive the two orientation lines from the durable log. Never throws: a
 * probe of any shape degrades to an omitted line, and the anchor stays valid
 * without them (the probe's worst-case pricing covers both line counts).
 */
export declare function deriveHandoffContext(events: ReadonlyArray<SessionEventLike>): HandoffContext;
export interface HandoffStaleness {
    stale: boolean;
    eventsAfter: number;
    lastWriteAtMs: number;
}
/**
 * The handoff checkpoint text for one window switch, factored out so the
 * availability probe (src/state.ts) can price the SAME shape the engine would
 * write: the compaction transaction refuses to run when the framed checkpoint
 * does not price strictly smaller than the shadowed content, so "is a click
 * useful" is a token-mass comparison against exactly this template.
 */
export declare function buildHandoffCheckpoint(generation: number, notesAssured: boolean, context?: HandoffContext, staleness?: HandoffStaleness): string;
/** The static (no derived context) variant; kept for compatibility and tests. */
export declare function handoffCheckpointText(generation: number, notesAssured: boolean): string;
/**
 * The longest template the engine can ever frame: late window number, both
 * orientation lines at their hard caps, STALE-notes wording, and a full
 * recent-activity tail of maxed entries. The availability probe prices THIS,
 * so its comparison always errs toward "inert" regardless of what the real
 * anchor ends up carrying (stale variant included).
 */
export declare function handoffCheckpointWorstCaseText(): string;
export declare class RolloverCompactionEngine extends BasicCompactionEngine {
    private readonly pending;
    private readonly rolloverCfg;
    private readonly ownCtx;
    private remindedGeneration;
    /** Last generation whose anti-churn skip was logged (a skip is otherwise silent). */
    private debouncedGeneration;
    private warnedGenerationUnavailable;
    private budgetFailures;
    /** Measured surface size right after the last switch (anti-churn baseline). */
    private postRolloverTotals;
    /** Compactions not authored by this engine already reported (dedup). */
    private foreignSeen;
    /** Sessions whose pre-existing history was adopted as the foreign baseline. */
    private foreignBaseline;
    /** Foreign compactions accumulated since the last window switch (insurance ledger). */
    private foreignSinceInsurance;
    /** Sessions whose forced rollover request came from the foreign-compaction insurance. */
    private foreignInsuranceArmed;
    constructor(ctx: CtxLike, config: BasicEngineConfigInput, rolloverCfg: RolloverEngineConfig, pending: PendingRollover);
    /**
     * Log-generation for dedup/observability only: it may never break the
     * compaction path, so an unreadable log degrades to 0 with a warning here.
     * The user-facing paths (tools, summarize) call sessionEvents() directly and
     * fail loud instead.
     */
    private generationOf;
    /**
     * Budget-measurement failure accounting, shared by the pressure band and the
     * forced-rollover pre-flight: an unmeasurable budget is a configuration
     * problem (no contextWindow), NOT a rollover refusal. Counting it here keeps
     * the degraded signal reachable on every path (review P1-A).
     */
    private noteBudgetFailure;
    private noticeRefusal;
    private noteRollover;
    /** Record the post-switch surface size so the next automatic switch must add real content. */
    private rememberPostRollover;
    /**
     * Report compactions this engine did not author. The official
     * dsh-compaction-basic (or a host engine) can win a pre-step race; without
     * this probe the loss is invisible and the plugin looks broken/harmless.
     * The first call adopts the session's existing history as the baseline, so a
     * resumed session never reports older windows as foreign.
     */
    noticeForeignCompactions(agent: {
        session: SessionLogLike;
    }): void;
    /**
     * The sole semantic override: instead of a model-written summary, install a
     * fixed structured handoff as the new window's anchor. Contract honored:
     * the framed checkpoint must price smaller than the shadowed content
     * (enforced loudly by the compaction transaction itself).
     */
    summarize(_input: unknown, agent: {
        session: SessionLogLike;
    }, _signal?: AbortSignal): Promise<{
        summary: ContentBlock[];
        provider: string;
        model: string;
    }>;
    /** Advisory notes probe — absent probe, probe throw, or true all keep the notes-first anchor. */
    private notesPresent;
    /**
     * Three-band policy on top of basic's threshold compaction, plus
     * new_context consumption: quiet → grace band (remind once, keep working)
     * → forced rollover. Non-pressure triggers (context-overflow) bypass the
     * bands straight to basic, matching "overflow forces one useful reduction".
     */
    compactIfNeeded(agent: AgentLike, trigger: string, signal?: AbortSignal): Promise<import("@deepseek-ai/dsh-compaction").CompactionResult | null>;
    /**
     * Manual /smart-compact path bookkeeping: basic's compactNow runs the
     * compaction transaction directly (selectCompactableRange + compactSurfaceRegion)
     * WITHOUT passing through compactIfNeeded, where every onRollover hook lives —
     * so a successful manual window switch was invisible to the ops probe
     * (rolloverCount stayed 0 forever). Wrap it: bookkeep on success with the
     * 'manual' trigger. A null return ("nothing to switch") or a throw is
     * fail-loud through the command's receipt instead — it is not a rollover
     * and must not inflate rolloverCount.
     */
    /**
     * Window switch requested by the continuation watcher after a degenerate
     * (zero-output) turn. Identical lossless path to the manual command, but
     * booked under its own trigger so the ops probe never claims a human asked.
     */
    rolloverForContinuation(agent: AgentLike): Promise<import("@deepseek-ai/dsh-compaction").CompactionResult | null>;
    compactNow(agent: AgentLike, signal?: AbortSignal, sourceCommandId?: string): Promise<import("@deepseek-ai/dsh-compaction").CompactionResult | null>;
}
export {};
