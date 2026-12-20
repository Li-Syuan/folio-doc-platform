const { test } = require("node:test");
const assert = require("node:assert/strict");
const { moveStage } = require("../static/route-map.js");
test("moving a parallel stage preserves its rules and reviewer order", () => {
  const a = {
      name: "A",
      reviewers: [1, 2],
      when: { key: "amount", op: "gt", value: "200" },
    },
    b = { manager: "unit" },
    c = { manager: "parent" };
  const stages = [a, b, c];
  assert.equal(moveStage(stages, 0, 2), true);
  assert.deepEqual(stages, [b, c, a]);
  assert.equal(moveStage(stages, 2, 0), true);
  assert.deepEqual(stages, [a, b, c]);
  for (const i of [null, NaN, -1, 5, 0])
    assert.equal(moveStage(stages, i, 0), false);
  assert.deepEqual(stages, [a, b, c]);
});
