'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readyArtifacts} = require('../src/collect/navigation_artifact_inventory.cjs');
const artifact = {id: 1, name: 'handoff', digest: 'sha256:' + 'a'.repeat(64), expired: false};

test('waits for metadata visibility and digest without uploading again', async () => {
  const replies = [[], [{...artifact, digest: null}], [artifact]];
  let reads = 0, delays = 0;
  assert.deepEqual(await readyArtifacts(async () => replies[reads++], ['handoff'], {
    attempts: 3, delay: async () => {delays++;}
  }), [artifact]);
  assert.equal(reads, 3); assert.equal(delays, 2);
});

test('missing metadata stops after bounded reads', async () => {
  let reads = 0;
  await assert.rejects(readyArtifacts(async () => {reads++; return [];}, ['handoff'], {
    attempts: 2, delay: async () => {}
  }), /bounded metadata retries/);
  assert.equal(reads, 2);
});

test('duplicate and expired artifacts fail immediately', async () => {
  for (const inventory of [[artifact, artifact], [{...artifact, expired: true}]]) {
    await assert.rejects(readyArtifacts(async () => inventory, ['handoff'], {
      delay: async () => {throw Error('must not retry corruption');}
    }), /Expired or duplicate/);
  }
});
