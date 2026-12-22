export function requestRollover(pending, agent) {
    pending.add(agent.session);
    return 'Rollover requested. Finish the current step; before the next step a fresh context window is opened (the request stays armed and retries until a switch commits; archived content stays recallable via ctx_history). If you have not written ctx_notes yet, do it in this step.';
}
/** Consume a pending request; true exactly once per request. */
export function consumeRollover(pending, session) {
    if (!pending.has(session))
        return false;
    pending.delete(session);
    return true;
}
//# sourceMappingURL=new-context.js.map