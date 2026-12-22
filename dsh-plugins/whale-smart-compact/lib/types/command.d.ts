/**
 * /smart-compact — the human-facing trigger for a seamless window switch.
 *
 * Semantics: "100% rollover" — the command ONLY executes against this
 * plugin's RolloverCompactionEngine (whose compactNow installs a fresh
 * context window with the zero-model-call handoff template). If another
 * engine owns the compaction slot, the command refuses loudly instead of
 * silently degrading to a lossy summary.
 *
 * Receipt design: success leads with a short head line (status marker, new
 * window number, archived volume) so one-line GUI truncation cannot hide the
 * key numbers; the body after the first newline makes the dispatching UI
 * render the card expandable with the full text.
 * @module dsh-smart-compact/command
 */
import { ManualCompactionError } from '@deepseek-ai/dsh-compaction';
/** The slice of a compaction result the receipt renders. */
export interface SmartCompactOutcome {
    shadowedSeqs: number[];
    shadowedTokenCount: number;
    summarySeq: number;
    /** Handoff checkpoint blocks; the rollover template carries "Context window #N opened.". Untyped: ContentBlock is a closed union. */
    summary?: ReadonlyArray<unknown>;
}
/** The slice of a budget snapshot the receipt renders. */
export interface BudgetLike {
    totalTokens: number;
    contextWindow: number;
    remaining: number;
}
export interface SmartCompactEngine {
    compactNow(agent: unknown, signal?: AbortSignal, sourceCommandId?: string): Promise<SmartCompactOutcome | null>;
}
export interface SmartCompactInvocation {
    rawInput: string;
    agent: unknown;
    signal: AbortSignal;
    commandId: string;
}
export interface CommandOutcome {
    kind: 'success' | 'error';
    text: string;
    sourceEventSeq?: number;
}
export interface SmartCompactDeps {
    /** This plugin's engine, or null when the slot was yielded to another owner. */
    engine: SmartCompactEngine | null;
    /** Name of the engine that owns the slot when yielded. */
    slotHolder?: string;
    logger: {
        info(msg: string): void;
        warn(msg: string): void;
        debug(msg: string): void;
    };
    /**
     * Advisory budget probe, split in two so the receipt never awaits after the
     * switch commits: the async half (model window lookup) runs BEFORE compactNow
     * and returns a synchronous meter read for the post-switch window. Absent,
     * throwing, or null = the receipt omits the remaining line.
     */
    prepareRemaining?: (agent: unknown) => Promise<(() => BudgetLike | null) | null>;
    /** Advisory notes probe; absent or throwing = the receipt omits the no-notes advisory line. */
    hasNotes?: (sessionId: string) => Promise<boolean>;
    /** Epoch ms of the newest notes write; feeds the stale-notes receipt line. Absent/throwing/null = line omitted. */
    lastNoteWrittenAt?: (sessionId: string) => Promise<number | null>;
}
/** Convert expected capability failures into concise human-only outcomes. */
export declare function expectedFailure(error: ManualCompactionError): CommandOutcome;
/** Execute one argument-free smart-compact request (always a window switch). */
export declare function executeSmartCompact(deps: SmartCompactDeps, invocation: SmartCompactInvocation): Promise<CommandOutcome>;
/** Register /smart-compact for every composed human-command adapter. */
export declare function registerSmartCompactCommand(ctx: {
    commands: {
        register(definition: {
            name: string;
            description: string;
            handler: (invocation: SmartCompactInvocation) => Promise<CommandOutcome>;
        }): unknown;
    };
    effect(fn: () => unknown, label?: string): void;
}, deps: SmartCompactDeps): void;
