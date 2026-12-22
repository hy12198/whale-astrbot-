/**
 * dsh-smart-compact configuration: load-time validated, fail-loud.
 * @module dsh-smart-compact/config
 */
import z from '@deepseek-ai/schemastery';
export interface ResolvedConfig {
    /** Master switch: false disables every tool and the engine (pure no-op). */
    enabled: boolean;
    /** Whether the rollover engine auto-triggers on threshold/overflow. */
    auto: boolean;
    /** Fraction of the model context window where wrap-up grace begins. */
    thresholdRatio: number;
    /**
     * Anti-churn floor: another automatic switch is refused until at least this
     * many tokens were added since the last one. Small windows carry a fixed base
     * (system prompt + tool schema) that can sit close to the threshold, so a % rule
     * alone would switch on nearly every step. 0 disables the guard.
     */
    minAddedTokens: number;
    /** Extra tokens granted after the threshold before a forced rollover. */
    fallbackBufferTokens: number;
    /** Hard cap for any single tool output, estimated tokens. */
    maxToolOutputTokens: number;
    /** Root directory for per-session notes files. */
    notesDir: string;
    /** Retained recent-context fraction handed to the compaction engine (basic default 0.16). */
    retainRatio?: number;
    /** Per-provider thresholdRatio overrides (provider id → ratio); unlisted providers use thresholdRatio. */
    providerThresholds: Record<string, number>;
    /**
     * Recover a turn that ended at the output cap with NOTHING visible (reasoning
     * only). The host disarms the goal on that reason and nothing retries the
     * turn, so without this a session stops until a human types "继续".
     */
    autoContinue: boolean;
    /** Consecutive recoveries allowed before the session is left alone (clamped 1..5). */
    maxConsecutiveRecoveries: number;
}
/**
 * Kiro's upstream errors cluster above ~70% of its 1M window (500 high-load /
 * 400 "input content length exceeds threshold"), the same reason dsh-kiro's own
 * engine defaults to 75% — keep that policy when smart-compact owns the slot.
 */
export declare const DEFAULT_PROVIDER_THRESHOLDS: Readonly<Record<string, number>>;
/**
 * Default auto-switch point. 0.75 is deliberately below the official
 * dsh-compaction-basic default (0.8): whichever engine crosses its own line
 * FIRST in a pre-step wins, so the rollover engine must sit strictly lower or
 * the official model-summary compaction preempts it every time (measured on
 * 2026-10-23..25: 100% of automatic compactions in ptc sessions were official).
 */
export declare const DEFAULT_THRESHOLD_RATIO = 0.75;
/** Default anti-churn floor (tokens added since the previous switch). */
export declare const DEFAULT_MIN_ADDED_TOKENS = 100000;
/** Default: recover zero-output max-tokens turns automatically. */
export declare const DEFAULT_AUTO_CONTINUE = true;
/** Default consecutive-recovery cap (a third failure means the window, not the turn, is the problem). */
export declare const DEFAULT_MAX_CONSECUTIVE_RECOVERIES = 2;
/** Effective threshold for a routed provider. */
export declare function thresholdFor(cfg: Pick<ResolvedConfig, 'thresholdRatio' | 'providerThresholds'>, provider: string | undefined): number;
export declare const Config: z<Schemastery.ObjectS<{
    enabled: z<boolean, boolean>;
    auto: z<boolean, boolean>;
    thresholdRatio: z<number, number>;
    minAddedTokens: z<number, number>;
    fallbackBufferTokens: z<number, number>;
    maxToolOutputTokens: z<number, number>;
    notesDir: z<string, string>;
    providerThresholds: z<import("@deepseek-ai/cosmokit").Dict<number, string>, import("@deepseek-ai/cosmokit").Dict<number, string>>;
    autoContinue: z<boolean, boolean>;
    maxConsecutiveRecoveries: z<number, number>;
}>, Schemastery.ObjectT<{
    enabled: z<boolean, boolean>;
    auto: z<boolean, boolean>;
    thresholdRatio: z<number, number>;
    minAddedTokens: z<number, number>;
    fallbackBufferTokens: z<number, number>;
    maxToolOutputTokens: z<number, number>;
    notesDir: z<string, string>;
    providerThresholds: z<import("@deepseek-ai/cosmokit").Dict<number, string>, import("@deepseek-ai/cosmokit").Dict<number, string>>;
    autoContinue: z<boolean, boolean>;
    maxConsecutiveRecoveries: z<number, number>;
}>>;
/** Validate untrusted plugin config; every failure names the offending key. */
export declare function resolveConfig(config: unknown): ResolvedConfig;
/** Rough char→token estimate used only for tool-output truncation budgets. */
export declare function estimateTokens(text: string): number;
/** Truncate text to a token budget on a line boundary, announcing the cut. */
export declare function truncateToTokens(text: string, budgetTokens: number, what: string): string;
