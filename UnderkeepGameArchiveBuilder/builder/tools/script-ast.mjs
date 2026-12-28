// Walk Acorn nodes without allocating an array for each level of the tree.
export function visit(node, callback, parent, grandparent) {
  callback(node, parent, grandparent);
  if (node.type === 'Literal' || node.type === 'Identifier') return;
  for (const key in node) {
    const value = node[key];
    if (Array.isArray(value)) {
      for (const child of value) if (child?.type) visit(child, callback, node, parent);
    } else if (value?.type) {
      visit(value, callback, node, parent);
    }
  }
}

export function applyEdits(code, edits) {
  edits.sort((a, b) => a.start - b.start || a.end - b.end);
  const parts = [];
  let cursor = 0;
  for (const { start, end, text } of edits) {
    parts.push(code.slice(cursor, start), text);
    cursor = end;
  }
  parts.push(code.slice(cursor));
  return parts.join('');
}
