/* Keep direct Next CLI production/dev invocations aligned with wrappers. */
// This directory belongs exclusively to Next builds. The launcher copies
// completed standalone bundles under .next-web before starting Node.
const DEFAULT_PRODUCTION_DIST_DIR = ".next-build";
const DEFAULT_DEVELOPMENT_DIST_DIR = ".next";

module.exports = {
  DEFAULT_PRODUCTION_DIST_DIR,
  DEFAULT_DEVELOPMENT_DIST_DIR,
};
