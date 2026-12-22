import { SessionArchiveReader, eventText, sessionEvents } from './history.js';
import { handoffCheckpointWorstCaseText } from './rollover.js';
/** How many sessions the ledger keeps (newest last). */
export const SESSION_LEDGER_LIMIT = 8;
/**
 * Merge one session's measurement into the bounded ledger.
 *
 * The state file used to carry a single global lastMeasure/lastSkip slot, so
 * whichever session wrote last erased every other session's evidence — on
 * 2026-11-03 the android-pane session's 40 silent pressure evaluations were
 * unrecoverable for exactly that reason. Newest entry stays last, oldest drop.
 */
export function mergeSessionLedger(existing, sessionId, patch, limit = SESSION_LEDGER_LIMIT) {
    const next = { ...(existing ?? {}) };
    const previous = next[sessionId];
    // Undefined fields never overwrite what a previous write recorded, and a
    // partial patch (a refusal without a fresh measurement) stays honest.
    const merged = { ...previous, ...patch };
    delete next[sessionId];
    next[sessionId] = merged;
    const keys = Object.keys(next);
    const overflow = keys.length - Math.max(1, limit);
    for (const key of keys.slice(0, Math.max(0, overflow)))
        delete next[key];
    return next;
}
/**
 * The framed-checkpoint token cost, estimated once: the checkpoint is a user
 * message with three text blocks (preamble+open tag, our fixed handoff
 * template, close tag) priced by the host meter, plus a safety margin so the
 * probe errs toward "inert" — a wrongly enabled click buys a red receipt,
 * a wrongly disabled click costs nothing (the command stays available).
 */
export function framedCheckpointTokenEstimate(estimateMessage) {
    // The longest template the engine can ever frame: no-notes wording, a late
    // window number, and both derived orientation lines at their hard caps —
    // so the real anchor (shorter or missing lines) always prices at or below
    // this bound and the probe keeps erring toward "inert".
    const template = handoffCheckpointWorstCaseText();
    const blocks = [
        { type: 'text', text: 'This is an automatically generated checkpoint condensing an earlier span of the conversation to free up context.\n\n<compacted-summary>' },
        { type: 'text', text: template },
        { type: 'text', text: '</compacted-summary>' },
    ];
    let base;
    if (typeof estimateMessage === 'function') {
        try {
            base = estimateMessage({ role: 'user', content: blocks });
        }
        catch {
            base = Math.ceil(template.length / 4);
        }
    }
    else {
        base = Math.ceil(template.length / 4);
    }
    // Margin covers host framing drift and keeps the comparison strictly biased
    // toward refusing a useless click.
    return base + 48;
}
/**
 * Compute button availability from the durable event stream plus the SAME
 * priced surface measurement the engine's manual path selects with. The
 * manual path selects retain=0, and its range ALWAYS ends one node short of
 * the newest surface node (selectCompactableRange's keepFromIdx lands on the
 * last index, then ends at keepFromIdx-1) — the newest message is never
 * shadowed. A click is useful exactly when that range's token mass exceeds
 * the framed checkpoint estimate (the engine refuses at >=; observed live:
 * "215 estimated framed tokens >= 193" → three red no-op receipts). A null
 * measurement (meter unavailable) degrades to the old text-presence
 * heuristic, which fails open.
 */
export function windowAvailability(events, pricedNodes, framedTemplateTokens = framedCheckpointTokenEstimate()) {
    const windows = new SessionArchiveReader(events, 0).listWindows();
    const windowNo = windows.length + 1;
    if (pricedNodes === null || pricedNodes.length === 0) {
        const archived = new Set(windows.flatMap((w) => w.shadowedSeqs));
        const live = events.filter((e) => !e.type.startsWith('compaction/') && !archived.has(e.seq));
        return { windowNo, archivable: live.some((e) => eventText(e) !== '') };
    }
    const bySeq = new Map(events.map((e) => [e.seq, e]));
    const headEvent = bySeq.get(pricedNodes[0].seq);
    const firstIdx = headEvent !== undefined && headEvent.type === 'system/message' ? 1 : 0;
    // keepFromIdx = last index (retain=0 admits it at once); the range ends at
    // keepFromIdx-1, so fewer than two priced nodes after the system head means
    // an empty range → the engine returns null ("no archiveable history").
    if (pricedNodes.length - 1 <= firstIdx)
        return { windowNo, archivable: false };
    let shadowedRouteTokens = 0;
    for (let index = firstIdx; index < pricedNodes.length - 1; index += 1)
        shadowedRouteTokens += pricedNodes[index].tokens;
    return { windowNo, archivable: shadowedRouteTokens > framedTemplateTokens };
}
/** The one route path; the client fetches it same-origin. */
export const STATE_ROUTE = '/dsh-smart-compact/state';
/**
 * Serve GET /dsh-smart-compact/state?sessionId=... with a JSON body
 * { ok, engineMounted, windowNo, archivable }.
 *
 * Registered only when the profile actually carries a webServer service
 * (headless profiles have none — the client then never gets state and fails
 * open to the always-clickable behavior). The registration rides ctx.effect,
 * so plugin unload removes the route with the fiber (no hot-reload residue).
 */
export function registerStateRoute(ctx, deps) {
    // The web server arrives through the plugin's inject list (same pattern as
    // dsh-html-dev's panel API) — that binds the ALREADY-LISTENING root
    // instance. A scope-chain get() probe was tried and rejected: on this cordis
    // it force-instantiated a SECOND WebServer on the plugin scope, whose init
    // then died on the taken port and failed the whole plugin fiber.
    const scope = ctx;
    let webServer;
    try {
        webServer = scope.webServer;
    }
    catch {
        webServer = undefined;
    }
    if (webServer === undefined || typeof webServer.register !== 'function') {
        deps.logger.info('dsh-smart-compact: no webServer service in this profile — button state route skipped (button stays click-through)');
        return;
    }
    const agents = ctx.agents;
    const tokenMeter = ctx.tokenMeter;
    const respond = (res, code, body) => {
        res.writeHead(code, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' });
        res.end(JSON.stringify(body));
    };
    const handler = async (req, res) => {
        if ((req.method ?? 'GET') !== 'GET') {
            respond(res, 405, { ok: false, reason: 'method-not-allowed' });
            return;
        }
        const url = new URL(req.url ?? '/', 'http://localhost');
        const sessionId = url.searchParams.get('sessionId') ?? '';
        if (sessionId === '') {
            respond(res, 400, { ok: false, reason: 'missing-sessionId' });
            return;
        }
        if (!deps.engineMounted) {
            respond(res, 200, { ok: true, engineMounted: false, slotHolder: deps.slotHolder ?? null, windowNo: null, archivable: false });
            return;
        }
        const agent = agents?.get(sessionId);
        if (agent === undefined) {
            // Unknown/cold session: fail open — the client keeps the button usable
            // and a click gets the authoritative receipt from the command path.
            respond(res, 200, { ok: false, reason: 'no-live-agent' });
            return;
        }
        try {
            const events = sessionEvents(agent.session);
            let pricedNodes = null;
            try {
                // Same meter instance the engine's manual path prices with.
                pricedNodes = tokenMeter?.measure(agent.session)?.nodes ?? null;
            }
            catch {
                pricedNodes = null;
            }
            const framed = framedCheckpointTokenEstimate(tokenMeter?.estimateMessage?.bind(tokenMeter));
            const { windowNo, archivable } = windowAvailability(events, pricedNodes, framed);
            respond(res, 200, { ok: true, engineMounted: true, windowNo, archivable });
        }
        catch (error) {
            respond(res, 200, { ok: false, reason: 'events-unavailable', detail: error instanceof Error ? error.message : String(error) });
        }
    };
    const cordis = ctx;
    cordis.effect(() => {
        try {
            const dispose = webServer.register({ kind: 'exact', path: STATE_ROUTE, handler });
            deps.logger.info('dsh-smart-compact: button state route registered at ' + STATE_ROUTE);
            return typeof dispose === 'function' ? dispose : undefined;
        }
        catch (error) {
            // A route collision must never fail the plugin fiber: the button just
            // stays click-through (fail-open) and the incident is logged.
            deps.logger.warn('dsh-smart-compact: button state route registration failed — ' + (error instanceof Error ? error.message : String(error)));
            return undefined;
        }
    }, 'dsh-smart-compact: button state route');
}
//# sourceMappingURL=state.js.map