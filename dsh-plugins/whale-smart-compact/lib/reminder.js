/** Consumption tiers as fractions of the context window (Codex-style). */
export const TIERS = [
    { fraction: 0.25, label: '25%' },
    { fraction: 0.5, label: '50%' },
    { fraction: 0.75, label: '75%' },
];
export const BRIEFING = `[dsh-smart-compact] This session runs Codex-style context window management:
- get_context_remaining: check your remaining context budget any time.
- ctx_notes: your working notes (goal / decisions / next steps / where details live). Write here BEFORE context pressure hits — notes survive rollover.
- ctx_history: after a rollover, recall exact original events (list windows, read seqs, search).
- new_context: you may request a fresh window when the current one is no longer useful.
Archive is lossless: nothing summarized away is ever lost.`;
export function tierNudge(usedFraction, label) {
    return `[dsh-smart-compact] Context consumption reached ${label} (${Math.round(usedFraction * 100)}% used). If key constraints and next steps are not in ctx_notes yet, write them now — a fresh window opens near the top of the range.`;
}
/**
 * Past the usable wall the next request has no completion budget left: the
 * model answers with reasoning only and the turn dies at the output cap with
 * nothing visible (2026-11-03). Tell it to land the work and ask for a window
 * switch itself — new_context is a zero-model-call rollover this plugin owns.
 */
export function wallNudge(totalTokens, usableWindow) {
    return `[dsh-smart-compact] The window is full: measured ${totalTokens} tokens exceed the ${usableWindow}-token ceiling this provider accepts (window minus reserved completion). The next answer gets no room and will be cut off with nothing visible. Land the current finding in your reply now, then call new_context at the next clean point (lossless switch, no model call).`;
}
export function graceNudge(remaining) {
    return `[dsh-smart-compact] LOW CONTEXT (${remaining} tokens remaining). Write your handoff state into ctx_notes NOW — goal, decisions, next steps, and where details live — before the automatic rollover.`;
}
/**
 * Register the reminder on the system-prompt waterfall. All state is
 * fiber-local (WeakMaps keyed by session), so unload drops everything and
 * each session tracks its own tier progress independently.
 */
export function attachReminder(ctx, deps) {
    let warnedNoField = false;
    const briefed = new WeakSet();
    const tiersDone = new WeakMap();
    const graceDone = new WeakMap();
    const wallDone = new WeakMap();
    const noBudgetSeen = new WeakSet();
    const observe = (observation) => {
        try {
            deps.onObservation?.(observation);
        }
        catch {
            // Observability must never break the reminder pass.
        }
    };
    const appendTo = (assembled, text) => {
        // DSH 0.2.x: the `system-prompt/assemble` waterfall passes a
        // PromptPresentation ({ sections, contexts, variables }), not the old
        // `{ system, developer }` strings. Append an output-only section —
        // `interpolate: false` so reminder text never expands prompt variables.
        // A waterfall-added section is preserved by refreshContext (the host
        // accepts sections contributed only by the waterfall).
        if (Array.isArray(assembled?.sections)) {
            return {
                ...assembled,
                sections: [...assembled.sections, { name: 'dsh-smart-compact:reminder', text, interpolate: false }],
            };
        }
        if (typeof assembled?.system === 'string')
            return { ...assembled, system: `${assembled.system}\n\n${text}` };
        if (typeof assembled?.developer === 'string')
            return { ...assembled, developer: `${assembled.developer}\n\n${text}` };
        return null;
    };
    ctx.on('system-prompt/assemble', async (...args) => {
        const next = args[args.length - 1];
        const assembled = await next();
        try {
            const context = (args.length >= 2 ? args[args.length - 2] : undefined);
            const session = context?.agent?.session;
            if (!session)
                return assembled;
            const budget = await deps.getBudget(session);
            if (!budget || budget.contextWindow <= 0) {
                if (!noBudgetSeen.has(session)) {
                    noBudgetSeen.add(session);
                    observe({ kind: 'no-budget' });
                }
                return assembled;
            }
            const usedFraction = 1 - budget.remaining / budget.contextWindow;
            const pieces = [];
            if (!briefed.has(session)) {
                briefed.add(session);
                pieces.push(BRIEFING);
                observe({ kind: 'briefed' });
            }
            const done = tiersDone.get(session) ?? new Set();
            for (const tier of TIERS) {
                if (usedFraction >= tier.fraction && !done.has(tier.label)) {
                    done.add(tier.label);
                    pieces.push(tierNudge(usedFraction, tier.label));
                    observe({ kind: 'tier', label: tier.label });
                }
            }
            tiersDone.set(session, done);
            const ratio = deps.thresholdFor?.(budget.provider) ?? deps.thresholdRatio;
            // Same equation as the engine band: the provider rejects once
            // input + requested completion exceeds the window, so the grace nudge must
            // honour the usable ceiling, not only the raw ratio.
            const usableWall = budget.usableWindow ?? budget.contextWindow;
            if (budget.totalTokens >= usableWall) {
                let generation = 0;
                try {
                    generation = deps.getWindowGeneration(session);
                }
                catch { /* degrade to once per session */ }
                if (wallDone.get(session) !== generation + 1) {
                    wallDone.set(session, generation + 1);
                    pieces.push(wallNudge(budget.totalTokens, usableWall));
                    observe({ kind: 'wall' });
                }
            }
            else if (budget.remaining <= deps.fallbackBufferTokens || usedFraction >= ratio || budget.totalTokens >= usableWall - deps.fallbackBufferTokens) {
                // Isolate the generation probe: a host that cannot count windows must
                // not take the briefing and the tier nudges down with it (they share
                // this try block). Degraded = the grace nudge fires once, with a warn.
                let generation = 0;
                try {
                    generation = deps.getWindowGeneration(session);
                }
                catch (error) {
                    deps.logger.warn(`[${deps.pluginName}] window-generation probe failed: ${error.message}; grace nudge will not repeat this session`);
                }
                if (graceDone.get(session) !== generation) {
                    graceDone.set(session, generation);
                    pieces.push(graceNudge(budget.remaining));
                    observe({ kind: 'grace' });
                }
            }
            if (pieces.length === 0)
                return assembled;
            const text = pieces.join('\n\n');
            const patched = appendTo(assembled, text);
            if (patched)
                return patched;
            if (!warnedNoField) {
                warnedNoField = true;
                deps.logger.warn(`[${deps.pluginName}] reminder could not find a system/developer field on the assembled prompt; falling back to log-only reminders`);
            }
            deps.logger.info(text);
            return assembled;
        }
        catch (error) {
            observe({ kind: 'pass-failed', reason: error.message ?? String(error) });
            deps.logger.warn(`[${deps.pluginName}] reminder pass failed: ${error.message}; continuing with the unmodified prompt`);
            return assembled;
        }
    });
}
//# sourceMappingURL=reminder.js.map