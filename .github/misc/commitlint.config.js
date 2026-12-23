// Canonical commit gate: <type>(:one-emoji:): <description>; see .github/skills/_shared/gitmoji.md.
// headerPattern must stay identical to .releaserc.json parserOpts (emoji <-> scope).
const canonical = require('./commitlint-plugin-canonical');

module.exports = {
  parserPreset: {
    parserOpts: {
      headerPattern: /^(\w*)(?:\(([^)]*)\))?!?: (.*)$/,
      headerCorrespondence: ['type', 'scope', 'subject'],
    },
  },
  plugins: [canonical],
  ignores: [
    (commit) => /^Merge\b/.test(commit),
    (commit) => /^Revert\b/.test(commit),
    (commit) => /^Initial commit\b/.test(commit),
    (commit) => commit.startsWith('chore(release):'),
  ],
  rules: {
    'canonical-scope': [2, 'always'],
    'type-enum': [
      2,
      'always',
      ['feat', 'fix', 'perf', 'docs', 'test', 'build', 'ci', 'refactor', 'style', 'chore'],
    ],
    'type-case': [2, 'always', 'lower-case'],
    'type-empty': [2, 'never'],
    'subject-empty': [2, 'never'],
    'subject-max-length': [2, 'always', 100],
    'header-max-length': [2, 'always', 120],
  },
};
