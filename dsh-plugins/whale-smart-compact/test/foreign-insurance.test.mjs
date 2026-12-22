import test from 'node:test';
import assert from 'node:assert/strict';

import { foldForeignCompactions, FOREIGN_INSURANCE_AFTER } from '../lib/foreign-insurance.js';

test('the insurance threshold is two foreign compactions', () => {
  assert.equal(FOREIGN_INSURANCE_AFTER, 2);
});

test('one foreign compaction is recorded but does not arm the fallback', () => {
  const first = foldForeignCompactions({ seen: 0, sinceInsurance: 0, foreign: 1 });
  assert.deepEqual(first, { seen: 1, sinceInsurance: 1, arm: false });
});

test('the second foreign compaction arms the fallback and resets the ledger', () => {
  const second = foldForeignCompactions({ seen: 1, sinceInsurance: 1, foreign: 2 });
  assert.deepEqual(second, { seen: 2, sinceInsurance: 0, arm: true });
});

test('a jump of several foreign compactions arms the fallback once', () => {
  const jump = foldForeignCompactions({ seen: 2, sinceInsurance: 0, foreign: 7 });
  assert.deepEqual(jump, { seen: 7, sinceInsurance: 0, arm: true });
});

test('no new foreign compaction leaves the ledger untouched', () => {
  const idle = foldForeignCompactions({ seen: 4, sinceInsurance: 1, foreign: 4 });
  assert.deepEqual(idle, { seen: 4, sinceInsurance: 1, arm: false });
});

test('insurance re-arms only after another two foreign compactions', () => {
  const third = foldForeignCompactions({ seen: 2, sinceInsurance: 0, foreign: 3 });
  assert.equal(third.arm, false);
  assert.equal(third.sinceInsurance, 1);
  const fourth = foldForeignCompactions({ seen: 3, sinceInsurance: 1, foreign: 4 });
  assert.equal(fourth.arm, true);
  assert.equal(fourth.sinceInsurance, 0);
});
