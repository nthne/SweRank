'use strict';

// Artifact upload finalization may precede visibility of its REST metadata/digest.
async function readyArtifacts(fetchInventory, names, options = {}) {
  const attempts = options.attempts ?? 12;
  const delay = options.delay ?? (() => new Promise(resolve => setTimeout(resolve, 5000)));
  const wanted = new Set(names);
  if (!names.length || wanted.size !== names.length) throw Error('Invalid expected artifact names');
  for (let attempt = 0; attempt < attempts; attempt++) {
    const artifacts = (await fetchInventory()).filter(a => wanted.has(a.name));
    if (new Set(artifacts.map(a => a.name)).size !== artifacts.length || artifacts.some(a => a.expired)) {
      throw Error('Expired or duplicate immutable handoff artifacts');
    }
    if (artifacts.length === names.length && artifacts.every(a => /^sha256:[a-f0-9]{64}$/.test(a.digest ?? ''))) {
      return artifacts;
    }
    if (attempt + 1 < attempts) await delay();
  }
  throw Error('Missing immutable handoff artifacts after bounded metadata retries');
}

module.exports = {readyArtifacts};
