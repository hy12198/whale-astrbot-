/**
 * The one visible piece: the composer rollover button.
 *
 * @module dsh-smart-compact/client/components
 */
import React from 'react';
/** Props the conversation renderer injects into a session-scoped slot entry. */
export interface SeatProps {
    sessionId?: string;
    /** Snapshot selector hook over the Session input machine (standard session props). */
    useInput?: (selector: (state: unknown) => unknown) => unknown;
    /** Stable public input actions for this Session (standard session props). */
    inputActions?: InputActionsFace;
    /** Older-host fallback: a point-in-time input snapshot. */
    input?: {
        draft?: unknown;
    };
}
/** Minimal composer action face the button needs. */
export interface InputActionsFace {
    setDraft(text: string): void;
    submit(): void;
}
/**
 * The click flow, factored out for unit tests: freeze the command into the
 * composer, submit through the host's own send path, then restore a non-command
 * draft. Measured against the host input machine — the enter event captures the
 * draft synchronously at submit, and the bare-token consume that fires on
 * settlement only clears a composer whose text still equals the token, so the
 * restored draft survives.
 */
export declare function runRollover(text: string, actions: InputActionsFace): void;
/**
 * The rollover button: one click writes the command into the composer and
 * submits it through the host's own send path — pixel-for-pixel the same route
 * an Enter press on a typed `/smart-compact` takes (adjudication, execution,
 * receipt rendering are all host-owned).
 *
 * Draft safety, measured against the host input machine: a bare-token command
 * consume clears the composer ONLY while the composer text equals the token,
 * so the pre-click draft is restored right after submit and survives the
 * command's asynchronous settlement untouched.
 */
export declare function CompactButton(props: SeatProps): React.ReactElement;
