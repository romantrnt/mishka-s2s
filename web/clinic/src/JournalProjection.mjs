// Operator-only view over one authorized journal snapshot. The full journal is untouched.
const rank = new Map([
  ['planned',0], ['queued',1], ['dispatch_started',2], ['started',3],
  ['completed',4], ['failed',4], ['cancelled',4],
]);

export function projectDialog(rows) {
  // A legacy or ambiguous output must never acquire someone else's receipt.
  const counts = new Map();
  for (const row of rows) if (row.kind === 'output' && row.responseId) {
    counts.set(row.responseId, (counts.get(row.responseId) || 0) + 1);
  }
  const active = new Map(), result = [];
  for (const row of rows) {
    const id = row.responseId;
    if (row.kind === 'output' && counts.get(id) === 1) {
      // Do not mutate authenticated source rows between paints or visits.
      const copy = {...row};
      active.set(id, copy); result.push(copy); continue;
    }
    const plan = row.kind === 'playback' ? active.get(id) : null;
    if (plan && rank.has(row.phase) && rank.has(plan.phase) && !row.signif) {
      if (rank.get(plan.phase) < 4 && rank.get(row.phase) > rank.get(plan.phase)) {
        plan.state = row.x; plan.phase = row.phase;
      }
      // Never regress a terminal state or promote dispatch to actual playback.
      continue;
    }
    result.push(row);
  }
  return result;
}
