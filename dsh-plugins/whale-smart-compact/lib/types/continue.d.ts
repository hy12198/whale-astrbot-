/** Producer-owned source kind for the continuation message (must not be the literal "plugin"). */
export declare const CONTINUATION_SOURCE_KIND = "plugin:dsh-smart-compact";
export interface ContinuationEventLike {
    type: string;
    seq?: number;
    data?: unknown;
}
export interface ContinuationSessionLike {
    id: string;
}
/** Structural view of the pieces of Agent this module consumes (no hard peer import). */
export interface ContinuationAgentLike {
    id?: string;
    session: ContinuationSessionLike;
    status?: string;
    whenIdle?: () => Promise<unknown>;
    inbox?: {
        nextTurn?: readonly unknown[];
    };
    followup?: (message: unknown) => void;
}
export interface GoalViewLike {
    id: string;
    revision: number;
    phase: string;
    activation: string;
}
export interface GoalsLike {
    get(agent: unknown): GoalViewLike | undefined;
    resume(agent: unknown, ref: {
        id: string;
        revision: number;
    }): unknown;
}
/** What one assistant message actually produced (the only thing the classifier reads). */
export interface AssistantSummary {
    hasText: boolean;
    hasToolCall: boolean;
}
export type ContinuationAction = 'goal-resume' | 'goal-already-armed' | 'message' | 'skipped';
export interface RecoveryInfo {
    sessionId: string;
    action: ContinuationAction;
    /** Window number opened by the pre-recovery mechanical switch, when one ran. */
    rollover: number | null;
    reason?: string;
}
export interface GiveUpInfo {
    sessionId: string;
    reason: string;
}
export interface ContinuationWatchDeps {
    logger: {
        info(msg: string): void;
        warn(msg: string): void;
    };
    /** Cap on consecutive recoveries before the session is left alone. */
    maxConsecutiveRecoveries: number;
    /** Live agent registry (ctx.agents). */
    agents: {
        get(sessionId: string): ContinuationAgentLike | undefined;
    };
    /** Optional goal service probe; absent profile = message path only. */
    goals?: () => GoalsLike | undefined;
    /** Current pressure; null/absent when unmeasurable. */
    measure?: (agent: ContinuationAgentLike) => Promise<{
        totalTokens: number;
        usableWindow: number;
    } | null>;
    /** Mechanical (zero model call) window switch; returns the new window number or null. */
    rollover?: (agent: ContinuationAgentLike) => Promise<number | null>;
    /** Durable flush so the injected message survives a crash. */
    flush?: (agent: ContinuationAgentLike) => Promise<unknown>;
    onRecovered?: (info: RecoveryInfo) => void;
    onGaveUp?: (info: GiveUpInfo) => void;
}
interface SessionState {
    /** Last assistant message content summary of the current turn. */
    lastAssistant: AssistantSummary | null;
    /** Consecutive degenerate recoveries (reset by a completed turn / real user message). */
    streak: number;
    /** Turn number already handled, so a replayed event never double-recovers. */
    lastHandledTurn: number | null;
    /** Whether a real human message was ever seen (subagent/automation guard). */
    human: boolean;
    /** Set after the cap was hit; cleared by a completed turn or a real user message. */
    gaveUp: boolean;
    lastAction: ContinuationAction | null;
    lastRecoverAt: string | null;
}
/** Classify one assistant message by the block types it actually carried. */
export declare function summarizeAssistantContent(content: unknown): AssistantSummary;
/**
 * The single trigger condition: an output-budget stop with no visible output.
 * A max-tokens turn that did produce text or a tool call is "unfinished work"
 * and stays entirely with the host's existing policy.
 */
export declare function isDegenerateTurnEnd(event: ContinuationEventLike, lastAssistant: AssistantSummary | null): boolean;
/** Continuation prompt injected on the message path. */
export declare function recoveryPrompt(options?: {
    rollover?: number | null;
}): string;
/** Build the continuation message (producer-owned source, so session format v4 accepts it). */
export declare function buildContinuationMessage(prompt: string): unknown;
export declare class ContinuationWatch {
    private readonly deps;
    private readonly states;
    /** The recovery currently running (awaitable via drain, e.g. before dispose/tests). */
    private inFlight;
    constructor(deps: ContinuationWatchDeps);
    /** Current state for a session (read-only view for tests/observability). */
    inspect(sessionId: string): Readonly<SessionState> | undefined;
    private stateOf;
    /**
     * Feed one session event. Synchronous by contract: the host publishes session
     * events without awaiting listeners, and a recovery is started in the
     * background so a slow measurement never stalls the event loop.
     */
    observe(session: ContinuationSessionLike, event: ContinuationEventLike): void;
    /** Wait for the in-flight recovery (tests, and a graceful dispose). */
    drain(): Promise<void>;
    private recover;
    private readGoal;
    private record;
    private giveUp;
}
export {};
