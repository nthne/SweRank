// Upload only the small metrics snapshot, through the official Actions artifact client.
const fs = require('fs');
const path = require('path');
(async () => {
  const root = path.resolve(process.argv[2]);
  const file = path.join(root, 'progress_snapshot.json');
  const state = JSON.parse(fs.readFileSync(file, 'utf8'));
  const {DefaultArtifactClient} = require(path.join(process.env.RUNNER_TEMP,
    'navigation-artifact-client/node_modules/@actions/artifact'));
  const shard = state.shard ?? process.env.SHARD ?? 0;
  const embedding = state.embedding || {};
  const stage = (state.stage || 'starting').replace(/[^a-z_]/g, '').slice(0,30);
  const name = `progress-s${shard}-e${state.evaluated_unique}-n${state.new_unique}-m${state.multihop_unique}-r${state.restored_unique}-a${state.accepted_unique}-b${embedding.new_completed||0}-z${embedding.new_total||0}-c${state.canonical_selected||0}-p${state.pending_unique||0}-g${stage}-t${Date.now()}`;
  const result = await new DefaultArtifactClient().uploadArtifact(name, [file], root,
    {retentionDays: 7, compressionLevel: 1});
  console.log(`PROGRESS ARTIFACT ${name} id=${result.id}`);
})().catch(error => { console.error(String(error)); process.exitCode = 1; });
