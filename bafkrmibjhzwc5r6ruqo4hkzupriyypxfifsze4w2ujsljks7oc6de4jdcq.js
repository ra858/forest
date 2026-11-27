// 3D link graph for the clearing page. Data: graph.json, written by graph-gen.py.
import ForceGraph3D from 'https://esm.sh/3d-force-graph@1';

const el = document.getElementById('forest-graph');
const base = document.documentElement.dataset.baseUrl || '/forest/';

const esc = s => s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

const res = await fetch(base + 'graph.json');
if (!res.ok) throw new Error(`graph.json: ${res.status} (run graph-gen.py after building)`);
const data = await res.json();

// d3 schemePaired (what nodeAutoColorBy uses). One colour per subject+taxon
// combination, handed out in order of first appearance.
const PALETTE = ['#a6cee3', '#1f78b4', '#b2df8a', '#33a02c', '#fb9a99', '#e31a1c',
                 '#fdbf6f', '#ff7f00', '#cab2d6', '#6a3d9a', '#ffff99', '#b15928'];
const keys = new Map();
const color = n => {
  const k = `${n.group}/${n.taxon || ''}`;
  if (!keys.has(k)) keys.set(k, PALETTE[keys.size % PALETTE.length]);
  return keys.get(k);
};

const graph = new ForceGraph3D(el)
  .width(el.clientWidth)
  .height(450)
  .backgroundColor('#000')
  .graphData(data)
  .nodeLabel(n => esc(n.title))
  .nodeVal(n => (n.taxon ? 1 : 4)) // index pages (no taxon) drawn bigger
  .nodeColor(color)
  .nodeOpacity(0.95)
  .linkColor(() => '#ffffff')
  .linkOpacity(0.25)
  .linkDirectionalArrowLength(3)
  .linkDirectionalArrowRelPos(1)
  .onNodeClick(n => { location.href = n.route + 'index.xml'; });

addEventListener('resize', () => graph.width(el.clientWidth));
