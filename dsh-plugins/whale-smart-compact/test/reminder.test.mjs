import test from 'node:test';
import assert from 'node:assert/strict';

import { attachReminder, BRIEFING } from '../lib/reminder.js';

function makeHarness({ usedFraction = 0.1, generation = 0, thresholdRatio = 0.9, fallbackBufferTokens = 8192 } = {}) {
  let listener;
  const ctx = {
    on(event, fn) {
      assert.equal(event, 'system-prompt/assemble');
      listener = fn;
    },
  };
  const observations = [];
  const session = { id: 'session-test' };
  const state = {
    contextWindow: 1_000_000,
    totalTokens: Math.round(1_000_000 * usedFraction),
    generation,
  };
  const deps = {
    fallbackBufferTokens,
    thresholdRatio,
    getBudget: async () => ({
      remaining: state.contextWindow - state.totalTokens,
      contextWindow: state.contextWindow,
      totalTokens: state.totalTokens,
      usableWindow: state.contextWindow,
      provider: 'test-provider',
    }),
    getWindowGeneration: () => state.generation,
    onObservation: (observation) => observations.push(observation),
    logger: { warn() {}, info() {} },
    pluginName: 'dsh-smart-compact',
  };
  attachReminder(ctx, deps);
  const run = async (assembled) => listener(assembled, { agent: { session } }, async () => assembled);
  return { run, observations, state, session };
}

function presentation() {
  return {
    sections: [{ name: 'identity', text: 'You are an AI agent.' }],
    contexts: [],
    variables: { model: 'test' },
  };
}

function reminderSections(assembled) {
  return assembled.sections.filter((section) => section.name === 'dsh-smart-compact:reminder');
}

test('appends reminder text as a new PromptPresentation section without mutating the input', async () => {
  const harness = makeHarness({ usedFraction: 0.1 });
  const input = presentation();
  const output = await harness.run(input);

  assert.equal(output.sections.length, 2);
  assert.equal(output.sections[0].name, 'identity');
  const [reminder] = reminderSections(output);
  assert.ok(reminder, 'reminder section was not appended');
  assert.equal(reminder.interpolate, false);
  assert.ok(reminder.text.includes(BRIEFING));
  assert.equal(input.sections.length, 1, 'input presentation must not be mutated');
  assert.deepEqual(output.contexts, input.contexts);
  assert.deepEqual(output.variables, input.variables);
});

test('delivers the 25% tier nudge once per session, then the 50% nudge at its tier', async () => {
  const harness = makeHarness({ usedFraction: 0.1 });
  await harness.run(presentation());

  harness.state.totalTokens = 300_000;
  const at25 = await harness.run(presentation());
  assert.match(reminderSections(at25)[0].text, /25%/);

  const at25Again = await harness.run(presentation());
  assert.equal(reminderSections(at25Again).length, 0);

  harness.state.totalTokens = 550_000;
  const at50 = await harness.run(presentation());
  assert.match(reminderSections(at50)[0].text, /50%/);
  assert.doesNotMatch(reminderSections(at50)[0].text, /25%/);
});

test('delivers the grace nudge when remaining budget falls inside the buffer', async () => {
  const harness = makeHarness({ usedFraction: 0.1 });
  harness.state.totalTokens = 996_000; // remaining 4,000 <= fallbackBufferTokens 8,192
  const output = await harness.run(presentation());
  const text = reminderSections(output).map((section) => section.text).join('\n');
  assert.match(text, /LOW CONTEXT/);
});

test('delivers the wall nudge when the usable wall is reached', async () => {
  const harness = makeHarness({ usedFraction: 0.1 });
  harness.state.totalTokens = 1_000_000;
  const output = await harness.run(presentation());
  const text = reminderSections(output).map((section) => section.text).join('\n');
  assert.match(text, /The window is full/);
});

test('a real DSH 0.2 PromptPresentation with no system field still receives reminders', async () => {
  const harness = makeHarness({ usedFraction: 0.1 });
  const input = presentation();
  assert.equal('system' in input, false);
  assert.equal('developer' in input, false);
  const output = await harness.run(input);
  assert.equal(reminderSections(output).length, 1);
  assert.ok(harness.observations.some((observation) => observation.kind === 'briefed'));
});
