/**
 * Pure policy for the foreign-compaction fallback rollover.
 *
 * Another compaction engine (the official LLM-summary engine or a host engine)
 * can win the pre-step race. A single foreign compaction is an incident worth
 * recording; two since the last window switch mean this plugin's lossless
 * rollover is not winning and the session is accumulating model-written
 * summaries again. The policy arms one forced `new_context` rollover at that
 * point — never before, and never twice for the same window.
 * @module dsh-smart-compact/foreign-insurance
 */
/** Foreign compactions since the last switch that arm the fallback rollover. */
export const FOREIGN_INSURANCE_AFTER = 2;
/**
 * Fold one newly observed foreign-compaction count into the per-session
 * insurance ledger.
 *
 * @param {{ seen: number, sinceInsurance: number, foreign: number }} state
 *   `seen`: the highest foreign count already processed this process;
 *   `sinceInsurance`: foreign compactions accumulated since the last switch;
 *   `foreign`: the current total non-smart-compact summaries in the session.
 * @returns {{ seen: number, sinceInsurance: number, arm: boolean }}
 *   `seen` is the new processed count (unchanged when nothing is new);
 *   `sinceInsurance` is the new ledger value (0 after arming);
 *   `arm` says whether this observation crosses the insurance threshold.
 */
export function foldForeignCompactions(state) {
    const delta = state.foreign - state.seen;
    if (!(delta > 0))
        return { seen: state.seen, sinceInsurance: state.sinceInsurance, arm: false };
    const sinceInsurance = state.sinceInsurance + delta;
    const arm = sinceInsurance >= FOREIGN_INSURANCE_AFTER;
    return { seen: state.foreign, sinceInsurance: arm ? 0 : sinceInsurance, arm };
}
