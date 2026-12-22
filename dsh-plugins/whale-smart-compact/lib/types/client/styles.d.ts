/**
 * Styles for the composer rollover button.
 *
 * Identity: deep-navy glass plate (constant across themes — the plate is always
 * dark, the same measured choice dsh-improve-prompt ships) + its own teal to
 * electric-blue to indigo ramp for the core. Animation vocabulary (orbit ring,
 * breathing core, press burst) is borrowed craft from dsh-plan-board's energy
 * core, re-tuned for a 31px circle; no colour is shared with sibling buttons.
 *
 * Layer order, bottom to top: halo (outside, behind) → plate → orbit ring →
 * core sprite → burst. The sprite is only ever a mask on .dsc-core; nothing is
 * drawn over it.
 *
 * @module dsh-smart-compact/client/styles
 */
export declare const STYLE_ATTR = "dsh-smart-compact";
export declare const css: string;
