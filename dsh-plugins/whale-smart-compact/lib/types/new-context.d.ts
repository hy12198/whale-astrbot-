/**
 * new_context: the model's escape hatch — request a fresh context window.
 * The request is parked on a session-keyed set and consumed at the next
 * agent/pre-step boundary, matching Codex's semantics (no mid-sample abort).
 * @module dsh-smart-compact/new-context
 */
import type { AgentLike } from './budget.js';
/** Session-keyed pending rollover requests. Owned by apply(), never module-level. */
export type PendingRollover = WeakSet<object>;
export declare function requestRollover(pending: PendingRollover, agent: AgentLike): string;
/** Consume a pending request; true exactly once per request. */
export declare function consumeRollover(pending: PendingRollover, session: object): boolean;
