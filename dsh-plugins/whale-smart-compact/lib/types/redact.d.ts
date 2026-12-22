/**
 * Mandatory sanitization for engine-authored text (v0.5.0).
 *
 * Every text the ENGINE authors — today the handoff checkpoint's Task /
 * Last-action anchors — passes through {@link redactText} before it is written
 * into a new window, a receipt, or a log line. Personal and company
 * information must never propagate through surfaces the engine composes
 * automatically, without a human in the loop.
 *
 * Scope boundary (deliberate): the verbatim archive (ctx_history) is NOT
 * redacted — lossless local recall of one's own session is the product's core
 * contract. This module covers authored surfaces only, and there is
 * deliberately no config switch (强制执行); the pattern set below is fixed.
 *
 * Redaction never echoes the matched content: logs and state carry counters
 * and labels only.
 *
 * @module dsh-smart-compact/redact
 */
export interface RedactionResult {
    /** Text with every match replaced by a labeled placeholder. */
    text: string;
    /** Total number of replacements performed. */
    redactions: number;
    /** Distinct labels that matched (e.g. 手机号, 邮箱, 企业名). */
    labels: string[];
}
/**
 * Redact every known pattern. Idempotent, never throws on any input: a
 * redaction hiccup returns the input unchanged rather than authoring a broken
 * anchor (the rollover transaction must not fail behind this layer).
 */
export declare function redactText(input: string): RedactionResult;
