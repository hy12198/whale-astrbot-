/**
 * Budget awareness: Codex-style tiered reminders injected through the
 * system-prompt waterfall, plus a standing one-time tool briefing.
 *
 * Three layers (each fires at most once per session per tier, tracked in
 * fiber-local WeakMaps — dispose drops all state):
 *   1. briefing  — injected on the first assembled prompt: tells the model
 *                  the mechanism exists at all (the携程-session gap: without
 *                  it the model never touches the tools).
 *   2. tiers     — at 25% / 50% / 75% context consumption, a short nudge.
 *   3. grace     — the engine's wrap-up band (consumption at/above
 *                  thresholdRatio, or remaining <= fallbackBufferTokens as a
 *                  belt-and-braces floor): write handoff notes now. Firing at
 *                  the threshold — not only when almost nothing is left — is
 *                  what makes the nudge arrive while there is still room to
 *                  act on it.
 * @module dsh-smart-compact/reminder
 */
import type { BudgetSnapshot } from './budget.js';
/** One reminder-pass outcome, surfaced into engine-state by the host wiring. */
export type ReminderObservation = {
    kind: 'briefed';
} | {
    kind: 'tier';
    label: string;
} | {
    kind: 'grace';
} | {
    kind: 'wall';
} | {
    kind: 'no-budget';
} | {
    kind: 'pass-failed';
    reason: string;
};
export interface ReminderDeps {
    /** Grace-band width in tokens; belt-and-braces floor for the grace reminder. */
    fallbackBufferTokens: number;
    /**
     * The engine's grace-band entry (rollover.ts three-band policy): once
     * consumption reaches this fraction the next rollover is near, so the
     * write-notes nudge must fire NOW — a reminder that waits until only a few
     * thousand tokens remain arrives when there is no room left to act on it
     * (the engine's own log-only grace line had exactly that late-firing gap).
     */
    thresholdRatio: number;
    /** Per-provider threshold resolver; absent = thresholdRatio for every provider. */
    thresholdFor?: (provider: string) => number;
    /** Live budget, or null when the model/window is unknown. */
    getBudget(session: object): Promise<BudgetSnapshot | null>;
    /** Current window generation (number of completed rollovers). */
    getWindowGeneration(session: object): number;
    logger: {
        info(msg: string): void;
        warn(msg: string): void;
        debug(msg: string): void;
    };
    pluginName: string;
    /**
     * Optional observability sink: every reminder-pass outcome lands here so
     * engine-state can show whether nudges actually reach the model. The
     * 2026-09-16 billing-session incident (a hot session fell through to the
     * host's LLM summarizer with zero reminders ever delivered) was invisible
     * precisely because this pass had no counters.
     */
    onObservation?: (observation: ReminderObservation) => void;
}
/** Consumption tiers as fractions of the context window (Codex-style). */
export declare const TIERS: ReadonlyArray<{
    fraction: number;
    label: string;
}>;
export declare const BRIEFING = "[dsh-smart-compact] This session runs Codex-style context window management:\n- get_context_remaining: check your remaining context budget any time.\n- ctx_notes: your working notes (goal / decisions / next steps / where details live). Write here BEFORE context pressure hits \u2014 notes survive rollover.\n- ctx_history: after a rollover, recall exact original events (list windows, read seqs, search).\n- new_context: you may request a fresh window when the current one is no longer useful.\nArchive is lossless: nothing summarized away is ever lost.";
export declare function tierNudge(usedFraction: number, label: string): string;
/**
 * Past the usable wall the next request has no completion budget left: the
 * model answers with reasoning only and the turn dies at the output cap with
 * nothing visible (2026-11-03). Tell it to land the work and ask for a window
 * switch itself — new_context is a zero-model-call rollover this plugin owns.
 */
export declare function wallNudge(totalTokens: number, usableWindow: number): string;
export declare function graceNudge(remaining: number): string;
/**
 * Register the reminder on the system-prompt waterfall. All state is
 * fiber-local (WeakMaps keyed by session), so unload drops everything and
 * each session tracks its own tier progress independently.
 */
export declare function attachReminder(ctx: {
    on(event: string, listener: (...args: unknown[]) => unknown): void;
}, deps: ReminderDeps): void;
