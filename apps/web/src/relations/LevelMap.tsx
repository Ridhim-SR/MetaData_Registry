/**
 * Three-level relations map. Fixed layouts, no physics, so nothing jumps or
 * overlaps, and each level stays small however many departments exist:
 *
 *   1. overview  every department on a circle; a curve joins related ones
 *   2. focus     one department in the centre, only its linked departments
 *                around it; each spoke is labelled with what is shared
 *   3. pair      two departments side by side: the datasets that match,
 *                joined by labelled lines (datasets appear only here)
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";

export type Effect = "off" | "flow" | "pulse";

export interface MapDept {
  id: string;
  name: string;
  /** Short label for the map ("Horticulture" for "Horticulture Department"). */
  short: string;
  datasets: number;
}

export interface MapRelation {
  a: string;
  b: string;
  /** Short words for what is shared: ["Aadhaar", "Mobile"]. */
  shared: string[];
  /** Colour of the strongest shared kind. */
  color: string;
  weight: number;
}

export interface MapPair {
  left: { id: string; name: string };
  right: { id: string; name: string };
  shared: string[];
  color: string;
}

export type MapLevel = { level: "overview" } | { level: "focus"; dept: string } | { level: "pair"; a: string; b: string };

export type MapClick =
  | { kind: "dept"; id: string }
  | { kind: "relation"; a: string; b: string }
  | { kind: "dataset"; id: string }
  | { kind: "pair"; left: string; right: string }
  | { kind: "background" };

interface Props {
  level: MapLevel;
  depts: MapDept[];
  relations: MapRelation[];
  /** Only for the pair level. */
  pairs: MapPair[];
  /** Highlighted item (selected dataset or pair), if any. */
  active?: string | null;
  effect: Effect;
  onClick: (c: MapClick) => void;
  height: number;
}

const INK = "#1e2a78";
const LINE = "rgba(30, 41, 110, 0.28)";
const FADED = "#c3c8d8";
const FONT = "Roboto, system-ui, sans-serif";

const truncate = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);
const textWidth = (s: string, size: number) => s.length * size * 0.56;

let ctx: CanvasRenderingContext2D | null | undefined;
/** Real rendered width of a label (falls back to an estimate). */
function measure(s: string, size: number, weight = 400) {
  if (ctx === undefined) ctx = typeof document !== "undefined" ? document.createElement("canvas").getContext("2d") : null;
  if (!ctx) return textWidth(s, size);
  ctx.font = `${weight} ${size}px ${FONT}`;
  return ctx.measureText(s).width;
}

/** Break a label into at most `max` lines of `width` px; the last one ends in … if cut. */
function wrap(s: string, width: number, size: number, weight = 400, max = 2): string[] {
  const words = s.split(/\s+/).filter(Boolean);
  const lines: string[] = [];
  let cur = "";
  for (let i = 0; i < words.length; i++) {
    const next = cur ? `${cur} ${words[i]}` : words[i];
    if (measure(next, size, weight) <= width || !cur) {
      cur = next;
      continue;
    }
    lines.push(cur);
    cur = words[i];
    if (lines.length === max - 1) {
      cur = words.slice(i).join(" ");
      break;
    }
  }
  lines.push(cur);
  const last = lines.length - 1;
  if (measure(lines[last], size, weight) > width) {
    let t = lines[last];
    while (t.length > 1 && measure(`${t}…`, size, weight) > width) t = t.slice(0, -1);
    lines[last] = `${t.trimEnd()}…`;
  }
  return lines.slice(0, max);
}

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [w, setW] = useState(800);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setW(el.clientWidth));
    ro.observe(el);
    setW(el.clientWidth);
    return () => ro.disconnect();
  }, []);
  return { ref, w };
}

export function LevelMap(props: Props) {
  const { ref, w } = useWidth();
  const [hover, setHover] = useState<{ x: number; y: number; title: string; sub: string } | null>(null);
  const [hot, setHot] = useState<string | null>(null);
  const levelKey = JSON.stringify(props.level);
  useEffect(() => {
    setHover(null);
    setHot(null);
  }, [levelKey]);
  const tip = (title: string, sub: string, key: string) => ({
    onMouseEnter: (e: React.MouseEvent) => {
      const box = ref.current!.getBoundingClientRect();
      setHover({ x: e.clientX - box.left, y: e.clientY - box.top, title, sub });
      setHot(key);
    },
    onMouseLeave: () => {
      setHover(null);
      setHot(null);
    },
  });

  let body: ReactNode;
  let svgHeight = props.height;
  if (props.level.level === "overview") body = <Overview {...props} w={w} h={svgHeight} hot={hot} tip={tip} />;
  else if (props.level.level === "focus") body = <Focus {...props} dept={props.level.dept} w={w} h={svgHeight} hot={hot} tip={tip} />;
  else {
    const rows = Math.max(uniq(props.pairs.map((p) => p.left.id)).length, uniq(props.pairs.map((p) => p.right.id)).length);
    svgHeight = Math.max(props.height, PAIR_HEAD + 110 + rows * PAIR_ROW);
    body = <Pair {...props} a={props.level.a} b={props.level.b} w={w} h={svgHeight} hot={hot} tip={tip} />;
  }

  return (
    <div ref={ref} className="relative h-full w-full overflow-y-auto" style={{ fontFamily: FONT }}>
      <style>{`
        .lm-flow { stroke-dasharray: 6 6; animation: lm-dash 1.2s linear infinite; }
        @keyframes lm-dash { to { stroke-dashoffset: -12; } }
        .lm-pulse { transform-box: fill-box; transform-origin: center; animation: lm-pulse 2.4s ease-in-out infinite; }
        @keyframes lm-pulse { 50% { transform: scale(1.08); } }
        .lm-hit { cursor: pointer; }
        @media (prefers-reduced-motion: reduce) { .lm-flow, .lm-pulse { animation: none; } }
      `}</style>
      <svg
        width={w}
        height={svgHeight}
        role="img"
        aria-label="Department relations map"
        onClick={(e) => {
          if (e.target === e.currentTarget) props.onClick({ kind: "background" });
        }}
      >
        {body}
      </svg>
      {hover && (
        <div
          className="pointer-events-none absolute px-3 py-2"
          style={{
            left: Math.min(hover.x + 12, w - 220),
            top: hover.y + 14,
            background: "#fff",
            borderRadius: 10,
            border: "1px solid #e6e8f2",
            boxShadow: "0 8px 24px rgba(20,28,77,0.12)",
            maxWidth: 220,
          }}
        >
          <div className="text-[13px] font-semibold" style={{ color: "#141c4d" }}>{hover.title}</div>
          <div className="text-[12px]" style={{ color: "#6b7280" }}>{hover.sub}</div>
        </div>
      )}
    </div>
  );
}

function uniq(xs: string[]) {
  return [...new Set(xs)];
}

type Tip = (title: string, sub: string, key: string) => object;
type Inner = Props & { w: number; h: number; hot: string | null; tip: Tip };

// ---------------------------------------------------------------------------
// 1. Overview: departments on a circle

/** Order so related departments sit next to each other (fewer crossings). */
function circleOrder(depts: MapDept[], relations: MapRelation[]): MapDept[] {
  const weight = (a: string, b: string) =>
    relations.find((r) => (r.a === a && r.b === b) || (r.a === b && r.b === a))?.weight ?? 0;
  const degree = (id: string) => relations.filter((r) => r.a === id || r.b === id).reduce((s, r) => s + r.weight, 0);
  const linked = depts.filter((d) => degree(d.id) > 0).sort((a, b) => degree(b.id) - degree(a.id));
  const order: MapDept[] = [];
  const left = new Set(linked.map((d) => d.id));
  let cur = linked[0];
  while (cur) {
    order.push(cur);
    left.delete(cur.id);
    const from: MapDept = cur;
    cur = linked
      .filter((d) => left.has(d.id))
      .sort((a, b) => weight(from.id, b.id) - weight(from.id, a.id) || degree(b.id) - degree(a.id))[0];
  }
  return [...order, ...depts.filter((d) => degree(d.id) === 0).sort((a, b) => a.short.localeCompare(b.short))];
}

function Overview({ depts, relations, effect, onClick, w, h, hot, tip }: Inner) {
  const ordered = circleOrder(depts, relations);
  const narrow = w < 560;
  const cx = w / 2;
  const cy = h / 2;
  const R = Math.max(60, Math.min(w / 2 - (narrow ? 70 : 140), h / 2 - 46));
  const pos = new Map(
    ordered.map((d, i) => {
      const t = -Math.PI / 2 + (i / Math.max(ordered.length, 1)) * Math.PI * 2;
      return [d.id, { x: cx + Math.cos(t) * R, y: cy + Math.sin(t) * R, t }];
    }),
  );
  const linkedTo = (id: string) => relations.some((r) => r.a === id || r.b === id);
  const hotDept = hot?.startsWith("d:") ? hot.slice(2) : null;
  const touches = (r: MapRelation) => !hotDept || r.a === hotDept || r.b === hotDept;
  const near = (id: string) =>
    !hotDept || id === hotDept || relations.some((r) => (r.a === hotDept && r.b === id) || (r.b === hotDept && r.a === id));

  return (
    <g>
      {relations.map((r) => {
        const p = pos.get(r.a)!;
        const q = pos.get(r.b)!;
        // Curve towards the centre: reads as a bundle, not a web.
        const mx = (p.x + q.x) / 2;
        const my = (p.y + q.y) / 2;
        const c = { x: mx + (cx - mx) * 0.55, y: my + (cy - my) * 0.55 };
        const on = touches(r);
        const key = `r:${r.a}|${r.b}`;
        const d = `M${p.x},${p.y} Q${c.x},${c.y} ${q.x},${q.y}`;
        return (
          <g key={key} className="lm-hit" onClick={() => onClick({ kind: "relation", a: r.a, b: r.b })}>
            <path d={d} fill="none" stroke="transparent" strokeWidth={14} {...tip(`${short(depts, r.a)} ↔ ${short(depts, r.b)}`, r.shared.join(" · "), key)} />
            <path
              d={d}
              fill="none"
              stroke={on && hotDept ? r.color : LINE}
              strokeOpacity={on ? 1 : 0.15}
              strokeWidth={1.2 + Math.min(r.weight, 10) * 0.35}
              className={effect === "flow" && hotDept && on ? "lm-flow" : undefined}
              pointerEvents="none"
            />
          </g>
        );
      })}
      {ordered.map((d) => {
        const p = pos.get(d.id)!;
        const r = 7 + Math.sqrt(Math.max(d.datasets, 1)) * 2.4;
        const has = linkedTo(d.id);
        const cos = Math.cos(p.t);
        const sin = Math.sin(p.t);
        const anchor = cos > 0.25 ? "start" : cos < -0.25 ? "end" : "middle";
        const lx = p.x + cos * (r + 8);
        const ly = p.y + sin * (r + 8) + (Math.abs(cos) <= 0.25 ? (sin > 0 ? 12 : -4) : 4);
        const count = relations.filter((x) => x.a === d.id || x.b === d.id).length;
        return (
          <g
            key={d.id}
            className="lm-hit"
            opacity={near(d.id) ? 1 : 0.3}
            onClick={() => onClick({ kind: "dept", id: d.id })}
            {...tip(d.name, has ? `Department · linked to ${count}` : "Department · no links yet", `d:${d.id}`)}
          >
            <circle cx={p.x} cy={p.y} r={r + 6} fill="transparent" />
            <circle
              cx={p.x}
              cy={p.y}
              r={r}
              fill={has ? INK : FADED}
              stroke="#fff"
              strokeWidth={2}
              className={effect === "pulse" && has ? "lm-pulse" : undefined}
            />
            <text x={lx} y={ly} textAnchor={anchor} fontSize={narrow ? 12 : 14} fontWeight={600} fill={has ? "#141c4d" : "#8a93a6"}>
              {truncate(d.short, narrow ? 16 : 30)}
            </text>
          </g>
        );
      })}
    </g>
  );
}

const short = (depts: MapDept[], id: string) => depts.find((d) => d.id === id)?.short ?? id;

// ---------------------------------------------------------------------------
// 2. Focus: one department and its linked departments

function Focus({ dept, depts, relations, effect, onClick, w, h, hot, tip }: Inner & { dept: string }) {
  const mine = relations.filter((r) => r.a === dept || r.b === dept).sort((x, y) => y.weight - x.weight);
  const cx = w / 2;
  const cy = h / 2;
  const narrow = w < 560;
  const R = Math.max(80, Math.min(w / 2 - (narrow ? 60 : 120), h / 2 - 50));
  const center = depts.find((d) => d.id === dept);
  if (!center) return null;

  return (
    <g>
      {mine.map((r, i) => {
        const other = r.a === dept ? r.b : r.a;
        const t = -Math.PI / 2 + (i / mine.length) * Math.PI * 2;
        const x = cx + Math.cos(t) * R;
        const y = cy + Math.sin(t) * R;
        const key = `s:${other}`;
        const isHot = hot === key || hot === `d:${other}`;
        // Room between this spoke and the next, at the label's radius.
        const room = mine.length > 1 ? 2 * R * 0.6 * Math.sin(Math.PI / mine.length) - 12 : 400;
        const fits = (s: string) => textWidth(s, 12) + 18 <= room;
        const full = r.shared.join(" · ");
        const two = r.shared.slice(0, 2).join(" · ") + (r.shared.length > 2 ? ` +${r.shared.length - 2}` : "");
        const label = fits(full) ? full : fits(two) ? two : `${r.shared.length} shared`;
        const lw = textWidth(label, 12) + 18;
        const lx = cx + Math.cos(t) * R * 0.6;
        const ly = cy + Math.sin(t) * R * 0.6;
        const o = depts.find((d) => d.id === other)!;
        const cos = Math.cos(t);
        const sin = Math.sin(t);
        const anchor = cos > 0.25 ? "start" : cos < -0.25 ? "end" : "middle";
        const nr = 7 + Math.sqrt(Math.max(o.datasets, 1)) * 2.2;
        return (
          <g key={other} className="lm-hit" onClick={() => onClick({ kind: "relation", a: dept, b: other })}>
            <line x1={cx} y1={cy} x2={x} y2={y} stroke="transparent" strokeWidth={16} {...tip(`${center.short} ↔ ${o.short}`, "Click to see the matching datasets", key)} />
            <line
              x1={cx}
              y1={cy}
              x2={x}
              y2={y}
              stroke={r.color}
              strokeOpacity={isHot ? 1 : 0.55}
              strokeWidth={1.5 + Math.min(r.weight, 10) * 0.3}
              className={effect === "flow" ? "lm-flow" : undefined}
              pointerEvents="none"
            />
            <g pointerEvents="none">
              <rect x={lx - lw / 2} y={ly - 11} width={lw} height={22} rx={11} fill="#fff" stroke={r.color} strokeOpacity={0.5} />
              <text x={lx} y={ly + 4} textAnchor="middle" fontSize={12} fontWeight={500} fill={r.color}>{label}</text>
            </g>
            <g {...tip(o.name, `Shares ${r.shared.join(", ")}`, `d:${other}`)}>
              <circle cx={x} cy={y} r={nr + 6} fill="transparent" />
              <circle cx={x} cy={y} r={nr} fill={INK} stroke="#fff" strokeWidth={2} className={effect === "pulse" ? "lm-pulse" : undefined} />
              <text
                x={x + cos * (nr + 8)}
                y={y + sin * (nr + 8) + (Math.abs(cos) <= 0.25 ? (sin > 0 ? 12 : -4) : 4)}
                textAnchor={anchor}
                fontSize={narrow ? 12 : 14}
                fontWeight={600}
                fill="#141c4d"
              >
                {truncate(o.short, narrow ? 16 : 30)}
              </text>
            </g>
          </g>
        );
      })}
      <g>
        <circle cx={cx} cy={cy} r={22} fill={INK} stroke="#fff" strokeWidth={3} />
        <text x={cx} y={cy + 42} textAnchor="middle" fontSize={16} fontWeight={700} fill="#141c4d">
          {truncate(center.short, 30)}
        </text>
        {mine.length === 0 && (
          <text x={cx} y={cy + 62} textAnchor="middle" fontSize={12} fill="#6b7280">
            Shares no scheme or ID column with another department yet
          </text>
        )}
      </g>
    </g>
  );
}

// ---------------------------------------------------------------------------
// 3. Pair: matching datasets of two departments, side by side

const PAIR_ROW = 78;
const PAIR_BOX = 46;
const PAIR_HEAD = 70;

function Pair({ a, b, depts, pairs, active, effect, onClick, w, h, hot, tip }: Inner & { a: string; b: string }) {
  const narrow = w < 560;
  const pad = narrow ? 12 : 28;
  const left = uniq(pairs.map((p) => p.left.id));
  const right = uniq(pairs.map((p) => p.right.id));
  const nameOf = (id: string) => pairs.find((p) => p.left.id === id)?.left.name ?? pairs.find((p) => p.right.id === id)?.right.name ?? id;
  const deptA = depts.find((d) => d.id === a);
  const deptB = depts.find((d) => d.id === b);
  const titleA = deptA?.short ?? a;
  const titleB = deptB?.short ?? b;
  // Boxes are as wide as the longest name needs (one width for both columns,
  // so they mirror each other), up to a cap; longer names wrap to two lines.
  const minGap = narrow ? 90 : 270;
  const colMax = Math.max(120, Math.min(300, (w - pad * 2 - minGap) / 2));
  const need = Math.max(
    150,
    ...[...left, ...right].map((id) => measure(nameOf(id), 14, 500) + 40),
    measure(titleA, 16, 700) + 8,
    measure(titleB, 16, 700) + 8,
  );
  const colW = Math.round(Math.min(colMax, need));
  const gap = Math.round(Math.max(minGap, Math.min(380, w - pad * 2 - colW * 2)));
  const lx = Math.round((w - colW * 2 - gap) / 2);
  const rx = lx + colW + gap;
  const linesOf = (id: string) => wrap(nameOf(id), colW - 32, 14, 500);
  const rows = Math.max(left.length, right.length, 1);
  // What every pair shares is said once, as chips in the header; a line gets
  // its own label only for what it shares beyond that.
  const common = pairs.length ? pairs[0].shared.filter((s) => pairs.every((p) => p.shared.includes(s))) : [];
  const commonColor = pairs[0]?.color ?? INK;
  const chipRows: { text: string; w: number }[][] = [];
  for (const text of common) {
    const cw = textWidth(text, 11.5) + 20;
    const row = chipRows[chipRows.length - 1];
    const used = row ? row.reduce((n, c) => n + c.w + 6, 0) : Infinity;
    if (row && used + cw <= gap - 16) row.push({ text, w: cw });
    else chipRows.push([{ text, w: cw }]);
  }
  const head = Math.max(PAIR_HEAD, 58 + chipRows.length * 28);
  // Header and rows as one block, centred vertically.
  const top = Math.max(20, Math.round((h - (head + rows * PAIR_ROW)) / 2));
  const rowsTop = top + head;
  const offL = rowsTop + ((rows - left.length) * PAIR_ROW) / 2;
  const offR = rowsTop + ((rows - right.length) * PAIR_ROW) / 2;
  const yL = (id: string) => offL + left.indexOf(id) * PAIR_ROW + PAIR_ROW / 2;
  const yR = (id: string) => offR + right.indexOf(id) * PAIR_ROW + PAIR_ROW / 2;
  const hotId = hot?.startsWith("ds:") ? hot.slice(3) : null;
  const x1 = lx + colW;
  const x2 = rx;
  const mx = (x1 + x2) / 2;

  // Pairs that share the same extras (beyond the header chips) are bundled
  // through one label in the middle lane. The labels sit in a single column,
  // spaced so they never touch, and every line runs into its label's edge.
  const room = gap - 36;
  const isOn = (p: MapPair) => {
    const key = `p:${p.left.id}|${p.right.id}`;
    return hot === key || active === key || hotId === p.left.id || hotId === p.right.id || active === p.left.id || active === p.right.id;
  };
  type Hub = { key: string; pairs: MapPair[]; extra: string[]; text: string; w: number; ideal: number; y: number; color: string };
  const hubMap = new Map<string, Hub>();
  for (const p of pairs) {
    const extra = p.shared.filter((s) => !common.includes(s));
    const key = extra.join("|");
    const hub = hubMap.get(key) ?? { key, pairs: [], extra, text: "", w: 0, ideal: 0, y: 0, color: p.color };
    hub.pairs.push(p);
    hubMap.set(key, hub);
  }
  let hubs = [...hubMap.values()];
  const useHubs = hubs.length > 1 || (hubs.length === 1 && hubs[0].extra.length > 0);
  if (!useHubs || hubs.length > 8) hubs = [];
  for (const hub of hubs) {
    const e = hub.extra;
    const options = e.length
      ? [`+ ${e.join(" · ")}`, `+ ${e.slice(0, 2).join(" · ")}${e.length > 2 ? `  +${e.length - 2}` : ""}`, `+ ${e[0]}${e.length > 1 ? `  +${e.length - 1}` : ""}`, `+${e.length} more`]
      : [`${common.join(" · ")} only`, "Only the shared IDs", "Only shared"];
    hub.text = options.find((t) => measure(t, 12, 500) + 24 <= room) ?? options[options.length - 1];
    hub.w = measure(hub.text, 12, 500) + 24;
    hub.ideal = hub.pairs.reduce((n, p) => n + yL(p.left.id) + yR(p.right.id), 0) / (hub.pairs.length * 2);
  }
  hubs.sort((m, n) => m.ideal - n.ideal);
  const HUB_GAP = 46;
  const spread = () => hubs.forEach((hub, i) => (hub.y = i === 0 ? hub.y : Math.max(hub.y, hubs[i - 1].y + HUB_GAP)));
  hubs.forEach((hub) => (hub.y = hub.ideal));
  spread();
  if (hubs.length) {
    const shift = hubs.reduce((n, hub) => n + hub.ideal - hub.y, 0) / hubs.length;
    hubs.forEach((hub) => (hub.y += shift));
    spread();
  }
  const hubOf = new Map<MapPair, Hub>();
  hubs.forEach((hub) => hub.pairs.forEach((p) => hubOf.set(p, hub)));
  const anyOn = pairs.some(isOn);

  const box = (id: string, x: number, y: number) => {
    const on = active === id || hotId === id;
    const lines = linesOf(id);
    const bh = lines.length > 1 ? PAIR_BOX + 14 : PAIR_BOX;
    return (
      <g key={id} className="lm-hit" onClick={() => onClick({ kind: "dataset", id })} {...tip(nameOf(id), "Dataset · click for details", `ds:${id}`)}>
        <rect
          x={x}
          y={y - bh / 2}
          width={colW}
          height={bh}
          rx={10}
          fill={on ? "#eef1fb" : "#fff"}
          stroke={on ? INK : "#dde1ef"}
          strokeWidth={on ? 1.5 : 1}
          filter="url(#lm-shadow)"
        />
        <text x={x + colW / 2} y={y + 5 - (lines.length - 1) * 9} textAnchor="middle" fontSize={14} fontWeight={500} fill="#26306e">
          {lines.map((l, k) => (
            <tspan key={k} x={x + colW / 2} dy={k === 0 ? 0 : 18}>{l}</tspan>
          ))}
        </text>
      </g>
    );
  };

  const count = (n: number) => `${n} matching dataset${n === 1 ? "" : "s"}`;

  return (
    <g>
      <defs>
        <filter id="lm-shadow" x="-10%" y="-30%" width="120%" height="160%">
          <feDropShadow dx="0" dy="1" stdDeviation="1.5" floodColor="#141c4d" floodOpacity="0.06" />
        </filter>
      </defs>
      <text x={lx + colW / 2} y={top + 18} textAnchor="middle" fontSize={16} fontWeight={700} fill="#141c4d">{wrap(titleA, colW, 16, 700, 1)[0]}</text>
      <text x={lx + colW / 2} y={top + 38} textAnchor="middle" fontSize={12.5} fill="#8a93a6">{count(left.length)}</text>
      <text x={rx + colW / 2} y={top + 18} textAnchor="middle" fontSize={16} fontWeight={700} fill="#141c4d">{wrap(titleB, colW, 16, 700, 1)[0]}</text>
      <text x={rx + colW / 2} y={top + 38} textAnchor="middle" fontSize={12.5} fill="#8a93a6">{count(right.length)}</text>
      {common.length > 0 && (
        <g>
          <text x={mx} y={top + 14} textAnchor="middle" fontSize={10.5} fontWeight={600} fill="#a3abbf" letterSpacing="0.08em">
            {pairs.length > 1 ? "ALL MATCHES SHARE" : "SHARED"}
          </text>
          {chipRows.map((row, ri) => {
            const rw = row.reduce((n, c) => n + c.w, 0) + (row.length - 1) * 6;
            let x = mx - rw / 2;
            return row.map((c) => {
              const cx = x;
              x += c.w + 6;
              return (
                <g key={c.text}>
                  <rect x={cx} y={top + 24 + ri * 28} width={c.w} height={22} rx={11} fill={`${commonColor}14`} stroke={commonColor} strokeOpacity={0.35} />
                  <text x={cx + c.w / 2} y={top + 39 + ri * 28} textAnchor="middle" fontSize={11.5} fontWeight={500} fill={commonColor}>{c.text}</text>
                </g>
              );
            });
          })}
        </g>
      )}
      {pairs.map((p) => {
        const y1 = yL(p.left.id);
        const y2 = yR(p.right.id);
        const hub = hubOf.get(p);
        let d: string;
        if (hub) {
          const hl = mx - hub.w / 2;
          const hr = mx + hub.w / 2;
          const c1 = (x1 + hl) / 2;
          const c2 = (hr + x2) / 2;
          d = `M${x1},${y1} C${c1},${y1} ${c1},${hub.y} ${hl},${hub.y} M${hr},${hub.y} C${c2},${hub.y} ${c2},${y2} ${x2},${y2}`;
        } else {
          d = `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
        }
        const key = `p:${p.left.id}|${p.right.id}`;
        const on = isOn(p);
        return (
          <g key={key} className="lm-hit" onClick={() => onClick({ kind: "pair", left: p.left.id, right: p.right.id })}>
            <path d={d} fill="none" stroke="transparent" strokeWidth={14} {...tip(`${p.left.name} ↔ ${p.right.name}`, `Both have ${p.shared.join(", ")}`, key)} />
            <path
              d={d}
              fill="none"
              stroke={p.color}
              strokeOpacity={on ? 0.95 : anyOn ? 0.12 : 0.38}
              strokeWidth={on ? 2.2 : 1.5}
              strokeLinecap="round"
              className={effect === "flow" && on ? "lm-flow" : undefined}
              pointerEvents="none"
            />
            <circle cx={x1} cy={y1} r={3.5} fill={p.color} opacity={anyOn && !on ? 0.3 : 1} pointerEvents="none" />
            <circle cx={x2} cy={y2} r={3.5} fill={p.color} opacity={anyOn && !on ? 0.3 : 1} pointerEvents="none" />
          </g>
        );
      })}
      {/* Labels after all lines, so no line runs over a label. */}
      {hubs.map((hub) => {
        const on = hub.pairs.some(isOn);
        const n = hub.pairs.length;
        const first = hub.pairs[0];
        return (
          <g
            key={`h:${hub.key}`}
            className="lm-hit"
            opacity={anyOn && !on ? 0.45 : 1}
            onClick={() => (n === 1 ? onClick({ kind: "pair", left: first.left.id, right: first.right.id }) : undefined)}
            {...tip(
              n === 1 ? `${first.left.name} ↔ ${first.right.name}` : `${n} matches`,
              hub.extra.length ? `Also share ${hub.extra.join(", ")}` : `Share only ${common.join(", ")}`,
              `h:${hub.key}`,
            )}
          >
            <rect
              x={mx - hub.w / 2}
              y={hub.y - 13}
              width={hub.w}
              height={26}
              rx={13}
              fill={on ? `${hub.color}1f` : "#fff"}
              stroke={hub.color}
              strokeOpacity={on ? 0.9 : 0.4}
              strokeWidth={on ? 1.4 : 1}
              filter="url(#lm-shadow)"
            />
            <text x={mx} y={hub.y + 4} textAnchor="middle" fontSize={12} fontWeight={500} fill={hub.extra.length ? hub.color : "#6b7280"}>
              {hub.text}
            </text>
          </g>
        );
      })}
      {left.map((id) => box(id, lx, yL(id)))}
      {right.map((id) => box(id, rx, yR(id)))}
      {pairs.length === 0 && (
        <text x={w / 2} y={rowsTop + PAIR_ROW / 2} textAnchor="middle" fontSize={12.5} fill="#6b7280">
          These departments are related through a shared scheme named in their descriptions, not through dataset columns.
        </text>
      )}
    </g>
  );
}
