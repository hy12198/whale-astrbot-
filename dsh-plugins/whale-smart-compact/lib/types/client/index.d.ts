/**
 * dsh-smart-compact — client half.
 *
 * One slot entry and nothing else:
 * - `conversation.input.right` — the circular rollover button, immediately
 *   before the composer submit action. The slot is a list and the host's
 *   trailing cluster is margin-left:auto, so existing buttons reflow left on
 *   their own (verified against @deepseek-ai/dsh-client-ui-conversation
 *   0.1.5-rc.1 slot contract and the shipped sibling buttons).
 *
 * The button has no host-side surface: clicking it drives the standard
 * inputActions (setDraft + submit) — the exact path an Enter press on a typed
 * `/smart-compact` takes.
 *
 * @module dsh-smart-compact/client
 */
/** Required client services. */
export declare const inject: string[];
interface SlotsFace {
    inject(seat: string, fn: () => unknown): unknown;
    register(options: {
        name: string;
        id?: string;
        priority?: number;
        order?: number;
        locale?: string;
        inject?: (sessionId: string) => unknown;
    }, component: unknown): unknown;
}
interface ClientContext {
    slots: SlotsFace;
    effect(fn: () => unknown | (() => void), label?: string): void;
}
/**
 * Attach the client half.
 *
 * @param ctx - client context carrying `slots`.
 */
export declare function apply(ctx: ClientContext): void;
export {};
