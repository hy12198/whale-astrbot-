window.__ModuleLoader__.load({
	id: "dsh-smart-compact",
	factory: (require) => {
		var module = { exports: {} };
		var exports = module.exports;
		Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
		//#region \0rolldown/runtime.js
		var __create = Object.create;
		var __defProp = Object.defineProperty;
		var __getOwnPropDesc = Object.getOwnPropertyDescriptor;
		var __getOwnPropNames = Object.getOwnPropertyNames;
		var __getProtoOf = Object.getPrototypeOf;
		var __hasOwnProp = Object.prototype.hasOwnProperty;
		var __copyProps = (to, from, except, desc) => {
			if (from && typeof from === "object" || typeof from === "function") for (var keys = __getOwnPropNames(from), i = 0, n = keys.length, key; i < n; i++) {
				key = keys[i];
				if (!__hasOwnProp.call(to, key) && key !== except) __defProp(to, key, {
					get: ((k) => from[k]).bind(null, key),
					enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable
				});
			}
			return to;
		};
		var __toESM = (mod, isNodeMode, target) => (target = mod != null ? __create(__getProtoOf(mod)) : {}, __copyProps(isNodeMode || !mod || !mod.__esModule || !__hasOwnProp.call(mod, "default") ? __defProp(target, "default", {
			value: mod,
			enumerable: true
		}) : target, mod));
		//#endregion
		let react = require("react");
		react = __toESM(react, 1);
		//#region src/client/components.ts
		/**
		* The one visible piece: the composer rollover button.
		*
		* Availability is semantic (v0.4.3): the button goes inert while the live
		* window has nothing to archive — right after a completed /smart-compact the
		* fresh window holds only the handoff checkpoint, so a second click would
		* just buy the host's "nothing to archive" error. The host half publishes
		* that condition on one same-origin state route; until state arrives (or if
		* it never does) the button fails OPEN and stays clickable.
		*
		* @module dsh-smart-compact/client/components
		*/
		/** Copy: concise Chinese for everyone — the user reads Chinese, the command
		* itself stays in English. No navigator-language guessing (the user's browser
		* reported a non-zh locale and shipped an English tooltip once). */
		const COPY = {
			aria: "一键换窗",
			title: "一键换窗 = /smart-compact（归档本窗口、开新窗，草稿保留）"
		};
		const COMMAND = "/smart-compact";
		/** How long the click animation plays; pure cosmetics, not an execution estimate. */
		const BUSY_MS = 1200;
		/** Steady-state poll interval for the availability route (localhost JSON, cheap). */
		const POLL_MS = 4e3;
		/** Post-click catch-up probes: the rollover commits asynchronously, so the
		* first refresh may still read the pre-click window. */
		const CLICK_REFRESH_MS = [
			1350,
			2600,
			4200
		];
		/**
		* Fetch the availability route. Any failure (route absent on an older host
		* half, headless profile, transient hiccup) resolves null — the caller fails
		* open. Returns null on non-2xx too: the state route speaks only in bodies.
		*/
		async function fetchWindowState(sessionId, signal) {
			try {
				const res = await fetch("/dsh-smart-compact/state?sessionId=" + encodeURIComponent(sessionId), { signal });
				if (!res.ok) return null;
				const body = await res.json();
				return body !== null && typeof body === "object" ? body : null;
			} catch {
				return null;
			}
		}
		/**
		* The inert decision, factored out for unit tests. A missing state (route
		* absent, fetch failed, first load in flight) fails OPEN: the button stays
		* clickable and a click gets the authoritative receipt from the host.
		*/
		function isInert(propsMissing, state) {
			if (propsMissing) return true;
			if (!state || state.ok !== true) return false;
			if (state.engineMounted === false) return true;
			return state.archivable === false;
		}
		/** Tooltip text for the current state; explains WHY the button is inert. */
		function buttonTitle(state) {
			if (state !== null && state !== void 0 && state.ok === true) {
				if (state.engineMounted === false) return "换窗不可用：压缩槽位由" + (state.slotHolder ?? "其它压缩引擎") + "持有";
				if (state.archivable === false) return "窗口 #" + String(state.windowNo ?? "?") + " 刚开、暂无可归档历史；发送下一条消息后可再次换窗";
			}
			return COPY.title;
		}
		/**
		* The click flow, factored out for unit tests: freeze the command into the
		* composer, submit through the host's own send path, then restore a non-command
		* draft. Measured against the host input machine — the enter event captures the
		* draft synchronously at submit, and the bare-token consume that fires on
		* settlement only clears a composer whose text still equals the token, so the
		* restored draft survives.
		*/
		function runRollover(text, actions) {
			actions.setDraft(COMMAND);
			actions.submit();
			if (text !== "" && text !== COMMAND) actions.setDraft(text);
		}
		/** Read the live draft, preferring the injected hook and falling back to a snapshot prop. */
		function readDraft(props) {
			if (typeof props.useInput === "function") {
				const value = props.useInput((state) => {
					const s = state;
					return s !== null && s !== void 0 && typeof s.draft === "string" ? s.draft : "";
				});
				if (typeof value === "string") return value;
			}
			const fallback = props.input !== void 0 ? props.input.draft : void 0;
			return typeof fallback === "string" ? fallback : "";
		}
		/**
		* The rollover button: one click writes the command into the composer and
		* submits it through the host's own send path — pixel-for-pixel the same route
		* an Enter press on a typed `/smart-compact` takes (adjudication, execution,
		* receipt rendering are all host-owned).
		*
		* Availability: inert while the host reports "nothing to archive" (fresh
		* window after a rollover) or a foreign compaction engine holds the slot —
		* polled so it re-enables by itself once the next real exchange lands.
		*
		* Draft safety, measured against the host input machine: a bare-token command
		* consume clears the composer ONLY while the composer text equals the token,
		* so the pre-click draft is restored right after submit and survives the
		* command's asynchronous settlement untouched.
		*/
		function CompactButton(props) {
			const t = COPY;
			const [busy, setBusy] = react.default.useState(false);
			const [windowState, setWindowState] = react.default.useState(null);
			const timers = react.default.useRef(/* @__PURE__ */ new Set());
			react.default.useEffect(() => () => {
				for (const id of timers.current) window.clearTimeout(id);
				timers.current.clear();
			}, []);
			const inert = isInert(props.sessionId === void 0 || props.inputActions === void 0, windowState);
			react.default.useEffect(() => {
				if (typeof props.sessionId !== "string") {
					setWindowState(null);
					return;
				}
				const sessionId = props.sessionId;
				let alive = true;
				const schedule = (fn, ms) => {
					const id = window.setTimeout(() => {
						timers.current.delete(id);
						if (alive) fn();
					}, ms);
					timers.current.add(id);
				};
				const tick = () => {
					(async () => {
						const state = await fetchWindowState(sessionId);
						if (!alive) return;
						setWindowState(state);
						schedule(tick, POLL_MS);
					})();
				};
				tick();
				return () => {
					alive = false;
				};
			}, [props.sessionId]);
			const refresh = react.default.useCallback((sessionId) => {
				for (const ms of CLICK_REFRESH_MS) {
					const id = window.setTimeout(() => {
						timers.current.delete(id);
						(async () => {
							const state = await fetchWindowState(sessionId);
							setWindowState((previous) => state === null ? previous : state);
						})();
					}, ms);
					timers.current.add(id);
				}
			}, []);
			const actions = props.inputActions;
			const draft = readDraft(props);
			const onClick = react.default.useCallback(() => {
				if (busy || inert) return;
				if (props.sessionId === void 0 || actions === void 0) return;
				runRollover(draft, actions);
				setBusy(true);
				refresh(props.sessionId);
				const id = window.setTimeout(() => {
					timers.current.delete(id);
					setBusy(false);
				}, BUSY_MS);
				timers.current.add(id);
			}, [
				actions,
				busy,
				draft,
				inert,
				props.sessionId,
				refresh
			]);
			return react.default.createElement("button", {
				type: "button",
				className: "dsc-btn",
				"data-busy": busy ? "true" : "false",
				"data-inert": inert ? "true" : "false",
				"aria-label": t.aria,
				"aria-disabled": inert ? "true" : "false",
				title: buttonTitle(windowState),
				onClick
			}, react.default.createElement("span", {
				className: "dsc-burst",
				"aria-hidden": "true",
				key: String(busy)
			}));
		}
		//#endregion
		//#region src/client/assets.ts
		/**
		* Generated light sprite, inlined as a data URI.
		*
		* Art direction: image-prompt style library, template `brand-identity-package`;
		* rendered by dsh-image-gen (gpt-image-2) — an amber-to-champagne-gold energy
		* vortex with a warm white-gold core and two outer orbit rings on pure black,
		* the rollover metaphor ("everything swirls down into the archive"). Downscaled
		* to 128px JPEG by sips (crop 700 -> 128). Gold edition per user direction
		* (deep, not pale; blue/purple rejected).
		*
		* The black background is a FEATURE, not waste: the texture renders inside the
		* button with `mix-blend-mode: screen`, so black disappears into the plate and
		* only the glowing vortex adds light — no alpha pipeline, no mask (a failed
		* mask-image rendered fully transparent and shipped as an all-black button
		* once). Never drawn over the glyph.
		*
		* @module dsh-smart-compact/client/assets
		*/
		/** Vortex texture — sits inside the plate under the glyph, screen-blended. */
		const VORTEX_URI = "data:image/jpeg;base64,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";
		//#endregion
		//#region src/client/styles.ts
		/**
		* Styles for the composer rollover button.
		*
		* Design contract with the row: the composer tool row is a family of small
		* circular colour chips with crisp white glyphs (the submit key is the blue
		* circle next door). The rollover button speaks that language — a bright
		* blue-to-indigo circle, a white collapsing-layers glyph — and gets its
		* "rollover" character from a dsh-image-generated vortex texture
		* (screen-blended into the plate: black vanishes, only light adds) plus a
		* white press burst. Distinct hue, shared shape language; nothing muddy, no
		* dark blob on either theme.
		*
		* Layer order, bottom to top: ::before halo (hover, outside) → plate gradient
		* → ::after vortex texture (screen-blend, spins on hover, rolls when busy) →
		* white glyph → burst ring. The texture never covers the glyph: blend screen
		* only adds light underneath it.
		*
		* @module dsh-smart-compact/client/styles
		*/
		const STYLE_ATTR = "dsh-smart-compact";
		const css = [
			`button.dsc-btn{position:relative !important;display:inline-flex !important;align-items:center !important;justify-content:center !important;flex:none !important;width:26px !important;height:26px !important;min-width:26px !important;max-width:26px !important;min-height:26px !important;max-height:26px !important;aspect-ratio:1/1;padding:0 !important;border-radius:999px !important;clip-path:circle(50% at 50% 50%) !important;overflow:hidden !important;cursor:pointer !important;border:1px solid rgba(255,214,140,.4);background:linear-gradient(150deg,#a86e14 0%,#4a3208 52%,#7a5510 100%);box-shadow:inset 0 1px 0 rgba(255,230,170,.4),inset 0 -8px 14px rgba(30,18,2,.5),0 1px 5px rgba(60,35,0,.45);transition:transform .18s ease,box-shadow .25s ease,-webkit-filter .25s ease,filter .25s ease;-webkit-user-select:none;user-select:none}`,
			`.dsc-btn:hover{-webkit-filter:brightness(1.1);filter:brightness(1.1);box-shadow:inset 0 1px 0 rgba(255,230,170,.45),inset 0 -8px 14px rgba(30,18,2,.45),0 0 18px rgba(255,180,60,.5),0 1px 6px rgba(60,35,0,.5)}`,
			`.dsc-btn:active{transform:scale(.92)}`,
			`.dsc-btn:focus-visible{outline:2px solid rgba(255,190,80,.85);outline-offset:2px}`,
			`.dsc-btn[data-inert='true']{opacity:.45;cursor:default !important}`,
			`.dsc-btn[data-inert='true']:hover{-webkit-filter:none;filter:none;box-shadow:inset 0 1px 0 rgba(255,230,170,.4),inset 0 -8px 14px rgba(30,18,2,.5),0 1px 5px rgba(60,35,0,.45)}`,
			`.dsc-btn[data-inert='true']:hover::before{opacity:0}`,
			`.dsc-btn[data-inert='true']:hover::after{opacity:.88;animation-duration:16s}`,
			`.dsc-btn[data-inert='true']:active{transform:none}`,
			`.dsc-btn[data-busy='true']{cursor:progress}`,
			`.dsc-btn::before{content:'';position:absolute;inset:-7px;border-radius:999px;background:radial-gradient(closest-side,rgba(255,180,60,.42),rgba(255,140,30,.16) 62%,transparent 78%);opacity:0;transition:opacity .28s ease;pointer-events:none}`,
			`.dsc-btn:hover::before{opacity:1}`,
			`.dsc-btn::after{content:'';position:absolute;inset:1px;border-radius:999px;clip-path:circle(49.4% at 50% 50%);background:url("${VORTEX_URI}") center/132% 132% no-repeat;mix-blend-mode:screen;opacity:.88;pointer-events:none;transition:opacity .25s ease;animation:dsc-vortex-spin 16s linear infinite}`,
			`.dsc-btn:hover::after{opacity:1;animation-duration:5s}`,
			`.dsc-btn[data-busy='true']::after{opacity:1;animation-duration:.8s}`,
			`.dsc-burst{position:absolute;inset:0;border-radius:999px;border:1.6px solid rgba(255,225,170,.95);opacity:0;transform:scale(.6);pointer-events:none}`,
			`.dsc-btn[data-busy='true'] .dsc-burst{animation:dsc-burst .62s ease-out forwards}`,
			`@keyframes dsc-vortex-spin{to{transform:rotate(360deg)}}`,
			`@keyframes dsc-burst{0%{opacity:.9;transform:scale(.62)}100%{opacity:0;transform:scale(1.85)}}`,
			`@media (prefers-reduced-motion:reduce){.dsc-btn::after,.dsc-btn:hover::after,.dsc-btn[data-busy='true']::after,.dsc-btn[data-busy='true'] .dsc-g-top,.dsc-btn[data-busy='true'] .dsc-g-bot,.dsc-btn[data-busy='true'] .dsc-g-slot{animation:none}.dsc-btn[data-busy='true'] .dsc-burst{animation:none;opacity:0}}`,
			`@supports selector(:has(*)){.dsc-btn{order:1}*:has(>[data-slot='conversation.input.right'])>:last-child:not(.dsc-btn){order:2}}`
		].join("\n");
		//#endregion
		//#region src/client/index.ts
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
		const inject = ["slots"];
		/**
		* Attach the client half.
		*
		* @param ctx - client context carrying `slots`.
		*/
		function apply(ctx) {
			ctx.effect(() => {
				if (typeof document === "undefined") return void 0;
				document.querySelectorAll("style[data-plugin=\"" + STYLE_ATTR + "\"]").forEach((node) => {
					node.remove();
				});
				const style = document.createElement("style");
				style.dataset.plugin = STYLE_ATTR;
				style.textContent = css;
				document.head.appendChild(style);
				return () => {
					style.remove();
				};
			}, "dsh-smart-compact: styles");
			if (ctx.slots === void 0) {
				console.error("[dsh-smart-compact] no slots service; composer button not registered");
				return;
			}
			ctx.effect(() => {
				try {
					return ctx.slots.inject("conversation.input.right", function* () {
						yield ctx.slots.register({
							name: "conversation.input.right",
							id: "dsh-smart-compact-button",
							order: 90,
							inject: (sessionId) => ({ sessionId })
						}, (slotProps) => react.default.createElement(CompactButton, slotProps));
					});
				} catch (error) {
					console.error("[dsh-smart-compact] button slot registration failed", error);
					return () => {};
				}
			}, "dsh-smart-compact: composer button");
		}
		//#endregion
		exports.apply = apply;
		exports.inject = inject;
		return module.exports;
	}
});

//# sourceMappingURL=client.js.map