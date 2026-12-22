/**
 * get_context_remaining: expose the model's live context-window budget.
 * @module dsh-smart-compact/budget
 */
import type { SessionLogLike } from './history.js';
/** Structural view of the pieces of Agent we consume (no hard peer import). */
export interface AgentLike {
    session: SessionLogLike & {
        id: string;
    };
    options?: {
        provider?: string;
        model?: string;
        maxTokens?: number;
    };
}
export interface CtxLike {
    tokenMeter: {
        measure(session: unknown): {
            totalTokens: number;
            surfaceTokens: number;
            baseline: {
                kind: string;
            };
        };
    };
    llm: {
        resolveModelInfo(provider: string, model: string, signal?: AbortSignal): Promise<{
            context?: {
                contextWindow?: number;
            };
            /** Adapter-published completion reservation for this model, when it has one. */
            defaultMaxTokens?: number;
        }>;
    };
    logger: {
        info(msg: string): void;
        warn(msg: string): void;
        debug(msg: string): void;
    };
}
export interface ModelTarget {
    provider: string;
    model: string;
}
/** Best-effort routed model target for an agent; throws naming the agent when unknown. */
export declare function resolveModelTarget(agent: AgentLike): ModelTarget;
export interface BudgetSnapshot {
    totalTokens: number;
    contextWindow: number;
    remaining: number;
    baselineKind: string;
    /** Routed provider the window belongs to (drives per-provider thresholds). */
    provider: string;
    /** Routed model that produced this measurement (audit: a stale target is visible here). */
    model?: string;
    /**
     * Completion tokens this host reserves on every request (max_tokens). The
     * provider budget is an EQUATION: input + requested completion must fit the
     * window, so the usable input ceiling is window - completionReserve, not the
     * window itself. 0 = unknown (behave as before).
     */
    completionReserve: number;
    /** Input ceiling the provider will actually accept: contextWindow - completionReserve. */
    usableWindow: number;
}
/** Completion reservation the host puts on each request (max_tokens), best effort. */
export declare function resolveCompletionReserve(agent: AgentLike, defaultMaxTokens?: number): number;
/** Measure current pressure against the routed model's window. */
export declare function measureBudget(ctx: CtxLike, agent: AgentLike, signal?: AbortSignal): Promise<BudgetSnapshot>;
/**
 * Resolve the model window now and hand back a synchronous meter read for
 * later (the /smart-compact receipt reads the post-switch window without an
 * await after the commit). Throws like measureBudget when the window is unknown.
 */
export declare function prepareBudget(ctx: CtxLike, agent: AgentLike, signal?: AbortSignal): Promise<() => BudgetSnapshot>;
/** Wrap-up advice shown when the session enters the pre-rollover grace band. */
export declare function wrapUpAdvice(remaining: number, fallbackBufferTokens: number): string | null;
