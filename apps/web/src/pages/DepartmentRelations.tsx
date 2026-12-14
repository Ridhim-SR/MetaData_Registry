/**
 * Department Relations: a three-level map (see relations/LevelMap.tsx).
 *
 *   All departments  ->  one department and its linked departments
 *                    ->  two departments' matching datasets, side by side
 *
 * Only a shared scheme or a shared ID column relates two departments. The
 * side panel names things as chips; column names (the proof) open on request.
 * Rules live in src/relations/rules.ts, so new departments appear by themselves.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { LevelMap, type MapClick, type MapDept, type MapLevel, type MapPair, type MapRelation } from "../relations/LevelMap";
import { buildRelationsGraph, type Evidence, type RelationsGraph } from "../relations/buildGraph";
import { CONNECTION_TYPES, type ConnectionType, type ConnectorRule } from "../relations/rules";
import { useRelationsData } from "../relations/useRelationsData";
import { ErrorBlock, LoadingBlock } from "../components/registry/StateBlocks";
import { humanizeRaw } from "../utils/format";

type TypeFilter = "all" | ConnectionType;

const ALL_TYPES = Object.keys(CONNECTION_TYPES) as ConnectionType[];
/** Types that relate departments; the rest (sensitive data) are notes. */
const LINK_TYPES = ALL_TYPES.filter((t) => CONNECTION_TYPES[t].links);
const SERIF = "Georgia, 'Noto Serif', 'Times New Roman', serif";
const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

// ---------------------------------------------------------------------------
// Index: who holds which common data (only data shared by 2+ departments)

interface DatasetInfo {
  fqn: string;
  name: string;
  dept: string;
  /** Evidence rows for common data in this dataset, one per item. */
  common: Evidence[];
}

interface Index {
  datasets: Map<string, DatasetInfo>;
  /** Common data id -> evidence rows (one per dataset holding it). */
  holders: Map<string, Evidence[]>;
  rules: Map<string, ConnectorRule>;
}

function buildIndex(graph: RelationsGraph): Index {
  // Only data that relates departments; general classifications are left out.
  const rules = new Map(graph.connectors.filter((c) => CONNECTION_TYPES[c.rule.type].links).map((c) => [c.rule.id, c.rule]));
  const datasets = new Map<string, DatasetInfo>();
  for (const d of graph.departments) {
    for (const ds of d.datasets) datasets.set(ds.fqn, { fqn: ds.fqn, name: humanizeRaw(ds.name), dept: d.slug, common: [] });
  }
  const holders = new Map<string, Evidence[]>();
  for (const e of graph.evidence) {
    if (!rules.has(e.connector)) continue;
    const info = datasets.get(e.dataset);
    if (!info || info.common.some((x) => x.connector === e.connector)) continue;
    info.common.push(e);
    if (!holders.has(e.connector)) holders.set(e.connector, []);
    holders.get(e.connector)!.push(e);
  }
  for (const info of datasets.values()) {
    info.common.sort((a, b) => rules.get(b.connector)!.weight - rules.get(a.connector)!.weight);
  }
  return { datasets, holders, rules };
}

/** Datasets in OTHER departments that share common data with this one. */
function matchesOf(index: Index, fqn: string): { info: DatasetInfo; shared: ConnectorRule[] }[] {
  const self = index.datasets.get(fqn);
  if (!self) return [];
  const out = new Map<string, ConnectorRule[]>();
  for (const e of self.common) {
    if (!CONNECTION_TYPES[index.rules.get(e.connector)!.type].links) continue;
    for (const h of index.holders.get(e.connector) ?? []) {
      if (h.department === self.dept) continue;
      if (!out.has(h.dataset)) out.set(h.dataset, []);
      out.get(h.dataset)!.push(index.rules.get(e.connector)!);
    }
  }
  return [...out].map(([id, shared]) => ({ info: index.datasets.get(id)!, shared }));
}

/** Pairs (this department's dataset, matching dataset) between two departments. */
function pairsBetween(index: Index, a: string, b: string) {
  const out: { from: DatasetInfo; to: DatasetInfo; shared: ConnectorRule[] }[] = [];
  for (const info of index.datasets.values()) {
    if (info.dept !== a) continue;
    for (const m of matchesOf(index, info.fqn)) if (m.info.dept === b) out.push({ from: info, to: m.info, shared: m.shared });
  }
  return out;
}

// ---------------------------------------------------------------------------
// Small UI pieces

function useCountUp(value: number): number {
  const [shown, setShown] = useState(value);
  const from = useRef(value);
  useEffect(() => {
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      setShown(value);
      from.current = value;
      return;
    }
    const start = performance.now();
    const begin = from.current;
    let frame = 0;
    const step = (now: number) => {
      const p = Math.min(1, (now - start) / 700);
      setShown(Math.round(begin + (value - begin) * (1 - (1 - p) ** 3)));
      if (p < 1) frame = requestAnimationFrame(step);
      else from.current = value;
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return shown;
}

function Stat({ value, label }: { value: number; label: string }) {
  const shown = useCountUp(value);
  return (
    <div className="flex items-baseline gap-1.5">
      <span className="font-bold tabular-nums" style={{ color: "#141c4d", fontSize: "1.5rem", lineHeight: 1 }}>{shown}</span>
      <span className="text-sm" style={{ color: "#6b7280" }}>{label}</span>
    </div>
  );
}

function ToolSelect<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (v: T) => void;
}) {
  return (
    <select
      aria-label={label}
      value={value}
      onChange={(e) => onChange(e.target.value as T)}
      className="h-8 w-full min-w-0 px-2 text-[12px] sm:w-auto"
      style={{ fontFamily: MONO, border: "1px solid #dfe3ee", borderRadius: 8, background: "#fff", color: "#26306e" }}
    >
      {options.map((o) => (
        <option key={o.value} value={o.value}>{label}: {o.label}</option>
      ))}
    </select>
  );
}

function IconButton({ title, onClick, children }: { title: string; onClick: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      onClick={onClick}
      className="flex h-8 w-8 items-center justify-center"
      style={{ border: "1px solid #dfe3ee", borderRadius: 8, background: "#fff", color: "#26306e" }}
    >
      {children}
    </button>
  );
}

function SectionLabel({ children }: { children: ReactNode }) {
  return (
    <div className="mt-4 mb-1.5 text-[11px] font-semibold uppercase" style={{ color: "#8a93a6", letterSpacing: "0.08em" }}>
      {children}
    </div>
  );
}

function Chip({ label, suffix, onClick, muted }: { label: string; suffix?: string; onClick: () => void; muted?: boolean }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="px-2.5 py-1 text-left text-[12.5px]"
      style={{
        border: "1px solid #d6dbf5",
        borderRadius: 6,
        background: muted ? "#fff" : "#f4f6ff",
        color: muted ? "#8a93a6" : "#26306e",
      }}
    >
      {label}
      {suffix && <span style={{ color: "#8a93a6" }}> · {suffix}</span>}
    </button>
  );
}

function CommonChip({ rule, onClick }: { rule: ConnectorRule; onClick: () => void }) {
  const color = CONNECTION_TYPES[rule.type].color;
  return (
    <button
      type="button"
      onClick={onClick}
      title={CONNECTION_TYPES[rule.type].label}
      className="inline-flex items-center gap-1.5 px-2 py-1 text-[12px]"
      style={{ fontFamily: MONO, border: `1px solid ${color}55`, borderRadius: 4, background: `${color}0f`, color }}
    >
      <span aria-hidden className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: color }} />
      {rule.label}
    </button>
  );
}

/** "both work on MGNREGA · both have an Aadhaar column" */
function sharedSentence(rules: ConnectorRule[]): string {
  const schemes = rules.filter((r) => r.type === "scheme").map((r) => r.label);
  const ids = rules.filter((r) => r.type === "joinable_id").map((r) => r.label);
  const parts: string[] = [];
  if (schemes.length) parts.push(`both work on ${schemes.join(", ")}`);
  if (ids.length === 1) parts.push(`both have ${/^[aeiou]/i.test(ids[0]) ? "an" : "a"} ${ids[0]} column`);
  if (ids.length > 1) parts.push(`both have ${ids.join(", ")} columns`);
  const text = parts.join(" · ");
  return text ? text[0].toUpperCase() + text.slice(1) : "";
}

/** Where the match was found: a column name, a tag or a description snippet. */
function MatchText({ e }: { e: Evidence }) {
  return (
    <span style={{ fontFamily: e.source === "description" ? undefined : MONO, color: "#6b7280" }}>
      {e.source === "glossary" && <span style={{ color: "#22543d" }} title="Confirmed by a glossary term">✓ </span>}
      {e.source === "description" ? `“${e.match}”` : e.match}
    </span>
  );
}

/** "Aadhaar number" → "Aadhaar": short words for labels on the map. */
const shortRule = (r: ConnectorRule) => r.label.replace(/\s+(number|code|id)$/i, "").replace(/\s*\/.*$/, "");
const colorOf = (rules: ConnectorRule[]) =>
  CONNECTION_TYPES[rules.some((r) => r.type === "scheme") ? "scheme" : "joinable_id"].color;
const uniqRules = (rules: ConnectorRule[]) => [...new Map(rules.map((r) => [r.id, r])).values()].sort((a, b) => b.weight - a.weight);

// ---------------------------------------------------------------------------
// Side panel: names as chips first; the proof (column names) only on request

/** What the panel shows beyond the map level itself. */
type Detail = { kind: "dataset"; id: string } | { kind: "pair"; left: string; right: string } | { kind: "common"; id: string } | null;

function Card({ eyebrow, title, onClose, children }: { eyebrow: string; title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="p-4" style={{ background: "#fff", borderRadius: 12, border: "1px solid #e6e8f2" }}>
      <div className="flex items-start justify-between gap-3">
        <div className="text-[11px] font-semibold uppercase" style={{ color: "#8a93a6", letterSpacing: "0.08em" }}>{eyebrow}</div>
        <button type="button" onClick={onClose} aria-label="Close" className="-mt-1 text-lg leading-none" style={{ color: "#8a93a6" }}>×</button>
      </div>
      <h2 className="mt-1 break-words" style={{ fontFamily: SERIF, color: "#141c4d", fontSize: "1.3rem", lineHeight: 1.2 }}>{title}</h2>
      {children}
    </div>
  );
}

function Proof({ pairs, title = "Show columns" }: { pairs: { from: DatasetInfo; to: DatasetInfo; shared: ConnectorRule[] }[]; title?: string }) {
  const side = (info: DatasetInfo, id: string) => info.common.find((e) => e.connector === id);
  return (
    <details className="mt-3 text-[12px]">
      <summary className="cursor-pointer select-none" style={{ color: "#3b5bdb" }}>{title}</summary>
      <ul className="mt-2 space-y-2">
        {pairs.map((p) => (
          <li key={`${p.from.fqn}|${p.to.fqn}`} className="break-words leading-snug">
            {pairs.length > 1 && <div style={{ color: "#26306e" }}>{p.from.name} ↔ {p.to.name}</div>}
            {p.shared.map((r) => {
              const a = side(p.from, r.id);
              const b = side(p.to, r.id);
              return (
                <div key={r.id} className="pl-2" style={{ color: "#6b7280" }}>
                  <span style={{ color: "#26306e" }}>{shortRule(r)}:</span> {a ? <MatchText e={a} /> : "—"} <span style={{ color: "#8a93a6" }}>↔</span>{" "}
                  {b ? <MatchText e={b} /> : "—"}
                </div>
              );
            })}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Panel({
  graph,
  index,
  level,
  detail,
  deptName,
  goLevel,
  setDetail,
  close,
}: {
  graph: RelationsGraph;
  index: Index;
  level: MapLevel;
  detail: Detail;
  deptName: (slug: string) => string;
  goLevel: (l: MapLevel, d?: Detail) => void;
  setDetail: (d: Detail) => void;
  close: () => void;
}) {
  const relationsOf = (slug: string) => graph.deptLinks.filter((l) => l.a === slug || l.b === slug);
  const back = () => setDetail(null);

  if (detail?.kind === "common") {
    const rule = index.rules.get(detail.id);
    if (!rule) return null;
    const rows = index.holders.get(rule.id) ?? [];
    const depts = [...new Set(rows.map((e) => e.department))];
    return (
      <Card eyebrow={CONNECTION_TYPES[rule.type].short} title={rule.label} onClose={back}>
        <p className="mt-1 text-[13px]" style={{ color: "#6b7280" }}>{CONNECTION_TYPES[rule.type].help}</p>
        <SectionLabel>Held by {plural(depts.length, "department")}</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {depts.map((d) => <Chip key={d} label={deptName(d)} onClick={() => goLevel({ level: "focus", dept: d })} />)}
        </div>
        <SectionLabel>In {plural(rows.length, "dataset")}</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {rows.map((e) => <Chip key={e.dataset} label={humanizeRaw(e.datasetName)} onClick={() => setDetail({ kind: "dataset", id: e.dataset })} />)}
        </div>
      </Card>
    );
  }

  if (detail?.kind === "dataset") {
    const info = index.datasets.get(detail.id);
    if (!info) return null;
    const matches = matchesOf(index, info.fqn);
    return (
      <Card eyebrow={`Dataset · ${deptName(info.dept)}`} title={info.name} onClose={back}>
        <SectionLabel>Shared</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {info.common.map((e) => <CommonChip key={e.connector} rule={index.rules.get(e.connector)!} onClick={() => setDetail({ kind: "common", id: e.connector })} />)}
        </div>
        <SectionLabel>Matches {plural(matches.length, "dataset")}</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {matches.map((m) => (
            <Chip
              key={m.info.fqn}
              label={m.info.name}
              suffix={deptName(m.info.dept)}
              onClick={() => goLevel({ level: "pair", a: info.dept, b: m.info.dept }, { kind: "pair", left: info.fqn, right: m.info.fqn })}
            />
          ))}
        </div>
        <Proof pairs={matches.map((m) => ({ from: info, to: m.info, shared: m.shared }))} />
        <Link to={`/datasets/${encodeURIComponent(info.fqn)}`} className="mt-4 inline-block text-[13px]" style={{ color: "#3b5bdb" }}>
          Open dataset →
        </Link>
      </Card>
    );
  }

  if (detail?.kind === "pair") {
    const A = index.datasets.get(detail.left);
    const B = index.datasets.get(detail.right);
    const shared = matchesOf(index, detail.left).find((m) => m.info.fqn === detail.right)?.shared ?? [];
    if (!A || !B) return null;
    return (
      <Card eyebrow="Matching datasets" title={`${A.name} ↔ ${B.name}`} onClose={back}>
        <p className="mt-1 text-[13px]" style={{ color: "#6b7280" }}>{deptName(A.dept)} ↔ {deptName(B.dept)}</p>
        <p className="mt-2 text-[13px]" style={{ color: "#26306e" }}>{sharedSentence(shared)}</p>
        <Proof pairs={[{ from: A, to: B, shared }]} />
        <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
          <button type="button" onClick={() => setDetail({ kind: "dataset", id: A.fqn })} style={{ color: "#3b5bdb" }}>{A.name} →</button>
          <button type="button" onClick={() => setDetail({ kind: "dataset", id: B.fqn })} style={{ color: "#3b5bdb" }}>{B.name} →</button>
        </div>
      </Card>
    );
  }

  if (level.level === "pair") {
    const { a, b } = level;
    const link = graph.deptLinks.find((l) => (l.a === a && l.b === b) || (l.a === b && l.b === a));
    const pairs = pairsBetween(index, a, b);
    const rules = uniqRules(link?.shared ?? pairs.flatMap((p) => p.shared));
    return (
      <Card eyebrow="Relation" title={`${deptName(a)} ↔ ${deptName(b)}`} onClose={close}>
        <p className="mt-2 text-[13px]" style={{ color: "#26306e" }}>{sharedSentence(rules)}</p>
        {link && link.confirmed.length > 0 && (
          <p className="mt-1 text-[12px]" style={{ color: "#22543d" }}>✓ Confirmed by glossary terms on both sides</p>
        )}
        <SectionLabel>Shared</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {rules.map((r) => <CommonChip key={r.id} rule={r} onClick={() => setDetail({ kind: "common", id: r.id })} />)}
        </div>
        <SectionLabel>{plural(pairs.length, "matching pair")}</SectionLabel>
        <div className="flex flex-wrap gap-1.5">
          {pairs.map((p) => (
            <Chip
              key={`${p.from.fqn}|${p.to.fqn}`}
              label={`${p.from.name} ↔ ${p.to.name}`}
              onClick={() => setDetail({ kind: "pair", left: p.from.fqn, right: p.to.fqn })}
            />
          ))}
        </div>
        {pairs.length > 0 && <Proof pairs={pairs} />}
      </Card>
    );
  }

  if (level.level === "focus") {
    const slug = level.dept;
    const d = graph.departments.find((x) => x.slug === slug);
    if (!d) return null;
    const rel = relationsOf(slug);
    const rules = uniqRules(rel.flatMap((l) => l.shared));
    const linkedDatasets = [...index.datasets.values()].filter((x) => x.dept === slug && matchesOf(index, x.fqn).length > 0);
    return (
      <Card eyebrow="Department" title={deptName(slug)} onClose={close}>
        <p className="mt-1 text-[13px]" style={{ color: "#6b7280" }}>
          {plural(d.datasetCount, "dataset")} · linked to {plural(rel.length, "department")}
        </p>
        {rel.length === 0 ? (
          <p className="mt-3 text-[13px]" style={{ color: "#4b5568" }}>Shares no scheme or ID column with another department yet.</p>
        ) : (
          <>
            <SectionLabel>Linked departments</SectionLabel>
            <div className="flex flex-wrap gap-1.5">
              {rel.map((l) => {
                const other = l.a === slug ? l.b : l.a;
                return <Chip key={other} label={deptName(other)} onClick={() => goLevel({ level: "pair", a: slug, b: other })} />;
              })}
            </div>
            <SectionLabel>Shared</SectionLabel>
            <div className="flex flex-wrap gap-1.5">
              {rules.map((r) => <CommonChip key={r.id} rule={r} onClick={() => setDetail({ kind: "common", id: r.id })} />)}
            </div>
            {linkedDatasets.length > 0 && (
              <>
                <SectionLabel>Datasets with matches</SectionLabel>
                <div className="flex flex-wrap gap-1.5">
                  {linkedDatasets.map((x) => <Chip key={x.fqn} label={x.name} onClick={() => setDetail({ kind: "dataset", id: x.fqn })} />)}
                </div>
              </>
            )}
          </>
        )}
        <Link to={`/departments/${encodeURIComponent(slug)}`} className="mt-4 inline-block text-[13px]" style={{ color: "#3b5bdb" }}>
          Open department →
        </Link>
      </Card>
    );
  }
  return null;
}

function Breadcrumb({ level, deptName, goLevel }: { level: MapLevel; deptName: (s: string) => string; goLevel: (l: MapLevel) => void }) {
  const crumb = (label: string, onClick?: () => void) =>
    onClick ? (
      <button type="button" onClick={onClick} className="hover:underline" style={{ color: "#3b5bdb" }}>{label}</button>
    ) : (
      <span className="font-medium" style={{ color: "#141c4d" }}>{label}</span>
    );
  const sep = <span aria-hidden style={{ color: "#b6bccb" }}>›</span>;
  return (
    <nav aria-label="Map level" className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px]">
      {crumb("All departments", level.level === "overview" ? undefined : () => goLevel({ level: "overview" }))}
      {level.level !== "overview" && (
        <>
          {sep}
          {crumb(
            deptName(level.level === "focus" ? level.dept : level.a),
            level.level === "pair" ? () => goLevel({ level: "focus", dept: level.a }) : undefined,
          )}
        </>
      )}
      {level.level === "pair" && (
        <>
          {sep}
          {crumb(`↔ ${deptName(level.b)}`)}
        </>
      )}
      <span className="ml-2 text-[12px]" style={{ color: "#8a93a6" }}>
        {level.level === "overview"
          ? "Click a department"
          : level.level === "focus"
            ? "Click a linked department to see the matching datasets"
            : "Click a dataset or a line for details"}
      </span>
    </nav>
  );
}

// ---------------------------------------------------------------------------
// Page

export function DepartmentRelationsPage() {
  const { departments, datasets, isLoading, error, refetch } = useRelationsData();
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [level, setLevel] = useState<MapLevel>({ level: "overview" });
  const [detail, setDetail] = useState<Detail>(null);
  const [fullscreen, setFullscreen] = useState(false);
  const stage = useRef<HTMLDivElement>(null);

  const types = useMemo(() => new Set<ConnectionType>(typeFilter === "all" ? ALL_TYPES : [typeFilter]), [typeFilter]);
  const graph = useMemo(() => buildRelationsGraph(departments, datasets, { types, geography: "any" }), [departments, datasets, types]);
  const index = useMemo(() => buildIndex(graph), [graph]);
  const deptName = useCallback(
    (slug: string) => humanizeRaw(graph.departments.find((d) => d.slug === slug)?.name ?? slug),
    [graph],
  );

  const goLevel = useCallback((l: MapLevel, d: Detail = null) => {
    setLevel(l);
    setDetail(d);
  }, []);
  useEffect(() => goLevel({ level: "overview" }), [typeFilter, goLevel]);

  const mapDepts: MapDept[] = useMemo(
    () =>
      graph.departments.map((d) => ({
        id: d.slug,
        name: deptName(d.slug),
        short: deptName(d.slug).replace(/\s+department$/i, "").replace(/^department of\s+/i, ""),
        datasets: d.datasetCount,
      })),
    [graph, deptName],
  );
  const mapRelations: MapRelation[] = useMemo(
    () => graph.deptLinks.map((l) => ({ a: l.a, b: l.b, shared: l.shared.map(shortRule), color: colorOf(l.shared), weight: l.weight })),
    [graph],
  );
  const mapPairs: MapPair[] = useMemo(() => {
    if (level.level !== "pair") return [];
    return pairsBetween(index, level.a, level.b).map((p) => ({
      left: { id: p.from.fqn, name: p.from.name },
      right: { id: p.to.fqn, name: p.to.name },
      shared: uniqRules(p.shared).map(shortRule),
      color: colorOf(p.shared),
    }));
  }, [index, level]);

  const onMap = useCallback(
    (c: MapClick) => {
      if (c.kind === "background") {
        // One level up.
        if (detail) setDetail(null);
        else if (level.level === "pair") goLevel({ level: "focus", dept: level.a });
        else goLevel({ level: "overview" });
      } else if (c.kind === "dept") goLevel({ level: "focus", dept: c.id });
      else if (c.kind === "relation") {
        const from = level.level === "focus" ? level.dept : c.a;
        goLevel({ level: "pair", a: from, b: from === c.a ? c.b : c.a });
      } else if (c.kind === "dataset") setDetail({ kind: "dataset", id: c.id });
      else setDetail({ kind: "pair", left: c.left, right: c.right });
    },
    [detail, level, goLevel],
  );

  useEffect(() => {
    const onChange = () => setFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);
  const toggleFullscreen = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else stage.current?.requestFullscreen?.();
  };

  const linkedDatasets = [...index.datasets.values()].filter((x) => matchesOf(index, x.fqn).length > 0).length;
  const showPanel = level.level !== "overview" || detail !== null;
  const mapHeight = fullscreen ? window.innerHeight : Math.max(420, Math.min(640, Math.round(window.innerHeight * 0.7)));
  const active = detail?.kind === "dataset" ? detail.id : detail?.kind === "pair" ? `p:${detail.left}|${detail.right}` : null;

  return (
    <div style={{ background: "var(--bg)" }}>
      <div className="page-container mx-auto w-full max-w-7xl px-4 pb-10 pt-8 sm:px-6 lg:px-8">
        <h1 className="font-bold" style={{ color: "#141c4d", fontSize: "clamp(1.6rem, 3.5vw, 2.1rem)", lineHeight: 1.2 }}>
          Department Relations
        </h1>
        <p className="mt-1 text-[15px]" style={{ color: "#6b7280" }}>
          Which departments work on the same schemes or keep the same IDs (Aadhaar, PAN…), so their data can be matched.
        </p>

        {isLoading && <div className="mt-6"><LoadingBlock lines={6} /></div>}
        {!isLoading && error && <div className="mt-6"><ErrorBlock message="Could not load the registry." onRetry={refetch} /></div>}

        {!isLoading && !error && (
          <>
            <div className="mt-4 flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
              <div className="flex flex-wrap gap-x-6 gap-y-2">
                <Stat value={graph.departments.length} label="Departments" />
                <Stat value={graph.deptLinks.length} label="Relations" />
                <Stat value={linkedDatasets} label="Linked datasets" />
              </div>
              <div className="grid w-full grid-cols-1 gap-2 sm:flex sm:w-auto sm:flex-wrap">
                <ToolSelect
                  label="Shared"
                  value={typeFilter}
                  onChange={setTypeFilter}
                  options={[{ value: "all", label: "All" }, ...LINK_TYPES.map((t) => ({ value: t, label: CONNECTION_TYPES[t].short }))]}
                />
              </div>
            </div>

            <div className="mt-4">
              <Breadcrumb level={level} deptName={deptName} goLevel={(l) => goLevel(l)} />
            </div>

            <div
              ref={stage}
              className={`mt-3 gap-3 ${showPanel ? "lg:grid lg:grid-cols-[minmax(0,1fr)_340px]" : ""}`}
              style={{ background: fullscreen ? "#f7f8fc" : undefined, padding: fullscreen ? 12 : 0 }}
            >
              <div
                className="relative"
                style={{ height: mapHeight, borderRadius: 12, border: "1px solid #e6e8f2", background: "#f7f8fc", overflow: "hidden" }}
              >
                <LevelMap
                  level={level}
                  depts={mapDepts}
                  relations={mapRelations}
                  pairs={mapPairs}
                  active={active}
                  effect="flow"
                  onClick={onMap}
                  height={mapHeight - 2}
                />
                <div className="absolute bottom-3 right-3">
                  <IconButton title={fullscreen ? "Exit full screen" : "Full screen"} onClick={toggleFullscreen}>
                    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden>
                      {fullscreen ? <path d="M5 1v4H1M11 1v4h4M15 11h-4v4M1 11h4v4" /> : <path d="M6 1H1v5M10 1h5v5M15 10v5h-5M1 10v5h5" />}
                    </svg>
                  </IconButton>
                </div>
              </div>
              {showPanel && (
                <div className="mt-3 lg:mt-0 lg:overflow-y-auto" style={{ maxHeight: mapHeight }}>
                  <Panel
                    graph={graph}
                    index={index}
                    level={level}
                    detail={detail}
                    deptName={deptName}
                    goLevel={goLevel}
                    setDetail={setDetail}
                    close={() => goLevel(level.level === "pair" ? { level: "focus", dept: level.a } : { level: "overview" })}
                  />
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
