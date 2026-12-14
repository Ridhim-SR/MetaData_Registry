/**
 * Turns registry departments + datasets into a department-relations graph.
 * Pure and synchronous: all the "why are these related" logic lives here and
 * in rules.ts, so it can be tested or moved to the API unchanged.
 */
import type { DatasetCard, Department, RegistryTag } from "../api/registry";
import {
  CONNECTION_TYPES,
  CONNECTORS,
  GEOGRAPHY_LEVELS,
  STRENGTH,
  type ConnectionType,
  type ConnectorRule,
  type GeographyLevel,
} from "./rules";

/**
 * Where a connector matched, most reliable first. "glossary" means a column
 * was tagged with the rule's glossary term: a confirmed match.
 */
export type EvidenceSource = "glossary" | "column" | "tag" | "table" | "description";

export interface Evidence {
  connector: string;
  department: string;
  dataset: string;
  datasetName: string;
  source: EvidenceSource;
  /** What matched: a column, a tag, or a snippet of the description. */
  match: string;
}

export interface DeptNode {
  slug: string;
  name: string;
  datasetCount: number;
  datasets: { fqn: string; name: string }[];
  /** Geography levels found in its datasets, coarse to fine. */
  geography: GeographyLevel[];
}

export interface ConnectorNode {
  rule: ConnectorRule;
  /** Departments with at least one dataset matching this connector. */
  departments: string[];
}

export interface DeptLink {
  a: string;
  b: string;
  /** Shared connectors, strongest first. */
  shared: ConnectorRule[];
  weight: number;
  strength: "strong" | "medium" | "weak";
  /** Type of the strongest shared connector (colours the line). */
  type: ConnectionType;
  /** Joinable IDs that BOTH departments confirmed with a glossary term. */
  confirmed: string[];
  /** Also held by both, but not a relation on its own (e.g. sensitive data). */
  alsoShared: ConnectorRule[];
}

export interface DatasetLink {
  a: string;
  b: string;
  shared: ConnectorRule[];
  weight: number;
  /** Also held by both, but not a relation on its own (e.g. sensitive data). */
  alsoShared: ConnectorRule[];
}

export interface RelationsGraph {
  departments: DeptNode[];
  connectors: ConnectorNode[];
  evidence: Evidence[];
  deptLinks: DeptLink[];
  datasetLinks: DatasetLink[];
  /** Before the geography filter. */
  totalDepartments: number;
  totalDatasets: number;
  /** Datasets whose column names were available as evidence. */
  datasetsWithColumns: number;
}

export interface BuildOptions {
  /** Connection types to draw. */
  types: ReadonlySet<ConnectionType>;
  /** Keep only departments with data at this geography level. */
  geography: "any" | GeographyLevel["id"];
}

const SOURCE_RANK: Record<EvidenceSource, number> = { glossary: 0, column: 1, tag: 2, table: 3, description: 4 };

function snippet(text: string, index: number, length: number): string {
  const start = Math.max(0, index - 30);
  const end = Math.min(text.length, index + length + 30);
  return `${start > 0 ? "…" : ""}${text.slice(start, end).trim()}${end < text.length ? "…" : ""}`;
}

function tagText(tag: RegistryTag | string): string {
  return typeof tag === "string" ? tag : tag.tagFQN || tag.name || "";
}

/** "Glossary.UIDAI_Aadhaar" and "UIDAI_Aadhaar" both match the term "UIDAI_Aadhaar". */
function hasGlossaryTerm(tags: RegistryTag[] | undefined, terms: string[]): string | null {
  for (const tag of tags ?? []) {
    const text = tagText(tag);
    const last = text.split(".").pop()!.toLowerCase();
    if (terms.some((term) => term.toLowerCase() === last)) return text;
  }
  return null;
}

type Match = { source: EvidenceSource; match: string };

function columns(card: DatasetCard) {
  return (card.tables ?? []).flatMap((table) => (table.columns ?? []).map((col) => ({ table, col })));
}

/**
 * Yes/no columns ABOUT an identifier ("is_aadhaar_linked", "Whether Aadhaar
 * No# is available ? (Y/N)") do not hold it, so records cannot be matched on them.
 */
const FLAG_COLUMN = /^(is|has|whether|if)[_\s]|[_\s](flag|yn|y_n)$|linked|available|seeded|verified|\(\s*y\s*\/\s*n\s*\)|\?/i;

function matchColumns(rule: ConnectorRule, card: DatasetCard): Match | null {
  // A glossary-tagged column wins over any name guess.
  if (rule.glossaryTerms?.length) {
    for (const { table, col } of columns(card)) {
      const term = hasGlossaryTerm(col.tags, rule.glossaryTerms);
      if (term) return { source: "glossary", match: `${table.name}.${col.name} → ${term}` };
    }
  }
  for (const { table, col } of columns(card)) {
    if (FLAG_COLUMN.test(`${col.name} ${col.displayName ?? ""}`)) continue;
    const text = `${col.name} ${col.displayName ?? ""} ${col.description ?? ""}`;
    if (rule.pattern.test(text)) return { source: "column", match: `${table.name}.${col.name}` };
  }
  return null;
}

function matchTags(rule: ConnectorRule, card: DatasetCard): Match | null {
  for (const tag of card.tags ?? []) {
    if (rule.pattern.test(tag)) return { source: "tag", match: tag };
  }
  for (const table of card.tables ?? []) {
    for (const tag of table.tags ?? []) {
      if (rule.pattern.test(tagText(tag))) return { source: "tag", match: `${table.name}: ${tagText(tag)}` };
    }
  }
  for (const { table, col } of columns(card)) {
    for (const tag of col.tags ?? []) {
      if (rule.pattern.test(tagText(tag))) return { source: "tag", match: `${table.name}.${col.name}: ${tagText(tag)}` };
    }
  }
  return null;
}

function matchText(pattern: RegExp, card: DatasetCard): Match | null {
  for (const { table, col } of columns(card)) {
    if (pattern.test(`${col.name} ${col.displayName ?? ""} ${col.description ?? ""}`)) {
      return { source: "column", match: `${table.name}.${col.name}` };
    }
  }
  for (const table of card.tables ?? []) {
    if (pattern.test(`${table.name} ${table.displayName ?? ""}`)) {
      return { source: "table", match: table.displayName || table.name };
    }
  }
  const text = `${card.name} ${card.description ?? ""}`.replace(/_/g, " ");
  const found = pattern.exec(text);
  return found ? { source: "description", match: snippet(text, found.index, found[0].length) } : null;
}

function matchDataset(rule: ConnectorRule, card: DatasetCard): Match | null {
  if (rule.scope === "column") return matchColumns(rule, card);
  if (rule.scope === "tag") return matchTags(rule, card);
  return matchText(rule.pattern, card);
}

function strengthOf(weight: number): DeptLink["strength"] {
  if (weight >= STRENGTH.strong) return "strong";
  if (weight >= STRENGTH.medium) return "medium";
  return "weak";
}

function byWeight(a: ConnectorRule, b: ConnectorRule) {
  return b.weight - a.weight || a.label.localeCompare(b.label);
}

function deptOf(card: DatasetCard): string {
  return card.department || card.service;
}

export function buildRelationsGraph(
  departmentsIn: Department[],
  datasets: DatasetCard[],
  options: BuildOptions,
): RelationsGraph {
  const rules = CONNECTORS.filter((r) => options.types.has(r.type));

  const datasetsByDept = new Map<string, DatasetCard[]>();
  for (const card of datasets) {
    const slug = deptOf(card);
    if (!datasetsByDept.has(slug)) datasetsByDept.set(slug, []);
    datasetsByDept.get(slug)!.push(card);
  }

  // Departments: every registry department, even one with no links yet, so a
  // newly onboarded department shows up (unconnected) instead of vanishing.
  const allDepartments: DeptNode[] = departmentsIn.map((d) => {
    const own = datasetsByDept.get(d.slug) ?? [];
    return {
      slug: d.slug,
      name: d.display_name || d.slug,
      datasetCount: Math.max(d.dataset_count, own.length),
      datasets: own.map((c) => ({ fqn: c.dataset, name: c.name || c.database })),
      geography: GEOGRAPHY_LEVELS.filter((level) => own.some((c) => matchText(level.pattern, c))),
    };
  });

  // 5. Geography is a filter: keep departments with data at the chosen level.
  const departments =
    options.geography === "any"
      ? allDepartments
      : allDepartments.filter((d) => d.geography.some((g) => g.id === options.geography));
  const kept = new Set(departments.map((d) => d.slug));

  // Evidence: one row per (connector, dataset) that matches.
  const evidence: Evidence[] = [];
  for (const card of datasets) {
    const department = deptOf(card);
    if (!kept.has(department)) continue;
    for (const rule of rules) {
      const hit = matchDataset(rule, card);
      if (hit) {
        evidence.push({ connector: rule.id, department, dataset: card.dataset, datasetName: card.name || card.database, ...hit });
      }
    }
  }
  evidence.sort((x, y) => SOURCE_RANK[x.source] - SOURCE_RANK[y.source]);

  // Connectors shared by two or more departments are the only ones that relate anything.
  const deptsByConnector = new Map<string, Set<string>>();
  const confirmedBy = new Map<string, Set<string>>(); // connector -> departments with glossary evidence
  for (const e of evidence) {
    if (!deptsByConnector.has(e.connector)) deptsByConnector.set(e.connector, new Set());
    deptsByConnector.get(e.connector)!.add(e.department);
    if (e.source === "glossary") {
      if (!confirmedBy.has(e.connector)) confirmedBy.set(e.connector, new Set());
      confirmedBy.get(e.connector)!.add(e.department);
    }
  }
  const connectors: ConnectorNode[] = rules
    .map((rule) => ({ rule, departments: [...(deptsByConnector.get(rule.id) ?? [])].sort() }))
    .filter((c) => c.departments.length >= 2);

  // Department links: every pair sharing at least one LINKING connector
  // (scheme, beneficiaries, ID column). Notes such as sensitive data ride along.
  const links = (r: ConnectorRule) => CONNECTION_TYPES[r.type].links;
  const pairs = new Map<string, ConnectorRule[]>();
  const notes = new Map<string, ConnectorRule[]>();
  for (const c of connectors) {
    const target = links(c.rule) ? pairs : notes;
    for (let i = 0; i < c.departments.length; i++) {
      for (let j = i + 1; j < c.departments.length; j++) {
        const key = `${c.departments[i]}|${c.departments[j]}`;
        if (!target.has(key)) target.set(key, []);
        target.get(key)!.push(c.rule);
      }
    }
  }
  const deptLinks: DeptLink[] = [...pairs].map(([key, sharedIn]) => {
    const [a, b] = key.split("|");
    const shared = sharedIn.sort(byWeight);
    const weight = shared.reduce((sum, r) => sum + r.weight, 0);
    const confirmed = shared
      .filter((r) => confirmedBy.get(r.id)?.has(a) && confirmedBy.get(r.id)?.has(b))
      .map((r) => r.id);
    const alsoShared = (notes.get(key) ?? []).sort(byWeight);
    return { a, b, shared, weight, strength: strengthOf(weight), type: shared[0].type, confirmed, alsoShared };
  });
  deptLinks.sort((x, y) => y.weight - x.weight);

  // Dataset links: datasets of DIFFERENT departments sharing a connector.
  const rulesById = new Map(rules.map((r) => [r.id, r]));
  const connectorsByDataset = new Map<string, Set<string>>();
  const deptOfDataset = new Map<string, string>();
  for (const e of evidence) {
    if ((deptsByConnector.get(e.connector)?.size ?? 0) < 2) continue;
    if (!connectorsByDataset.has(e.dataset)) connectorsByDataset.set(e.dataset, new Set());
    connectorsByDataset.get(e.dataset)!.add(e.connector);
    deptOfDataset.set(e.dataset, e.department);
  }
  const dsIds = [...connectorsByDataset.keys()];
  const datasetLinks: DatasetLink[] = [];
  for (let i = 0; i < dsIds.length; i++) {
    for (let j = i + 1; j < dsIds.length; j++) {
      const a = dsIds[i];
      const b = dsIds[j];
      if (deptOfDataset.get(a) === deptOfDataset.get(b)) continue;
      const bSet = connectorsByDataset.get(b)!;
      const both = [...connectorsByDataset.get(a)!]
        .filter((id) => bSet.has(id))
        .map((id) => rulesById.get(id)!)
        .sort(byWeight);
      const shared = both.filter(links);
      // Only specific links: a lone weak overlap would make a hairball.
      const weight = shared.reduce((sum, r) => sum + r.weight, 0);
      if (weight >= 2) datasetLinks.push({ a, b, shared, weight, alsoShared: both.filter((r) => !links(r)) });
    }
  }

  return {
    departments,
    connectors,
    evidence,
    deptLinks,
    datasetLinks,
    totalDepartments: allDepartments.length,
    totalDatasets: datasets.length,
    datasetsWithColumns: datasets.filter((c) => columns(c).length > 0).length,
  };
}
