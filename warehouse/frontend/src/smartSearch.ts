// Readiness v8 is independent of the existing Workshop v7 gate.
export const SMART_REVISION = 'a73e05b9c842';
export const SMART_FEATURES = ['tenant_ranked_parts','direction_constraints','dictionary_aliases','bounded_typo_search'] as const;
export function isSmartReady(value: unknown): boolean {
 if (!value || typeof value !== 'object') return false;
 const r = value as Record<string, unknown>;
 return r.status === 'ready' && r.contract_version === 8 && r.required_revision === SMART_REVISION
  && Array.isArray(r.database_revisions) && r.database_revisions.length === 1
  && [SMART_REVISION,'b94f62d18e07','b8716962f6b8','021e8f6f220c','41f9a2c87d10','5c7d9e1a320f','76af12de4b90','84d2c6fa190b','95c3e7b12a04','a6d94c72e310','b7e14d90c2f6','c8f21d6e903a','d3a82f1c904b','e4b93a2d715c','f5c84d31a620','c7e49f2a118d','d82f73c4a19e','e36c9a14b208','ac97f052e1b4','bd18a9f37c20','c4197e2a8d60','d5298f3b7a10','e641b3a20f97','f7a10b8c43d2','08b72c9d4e16','a12b34c56d78','b23c45d67e89','c34d56e78f90','c42e1109a001','a20261119056','a20261127001','a20261201001','a20261203001','c20261204001','d20261205001','d20261206001','d20261209001'].includes(r.database_revisions[0]) && Array.isArray(r.features)
  && SMART_FEATURES.every(f => (r.features as unknown[]).includes(f));
}
