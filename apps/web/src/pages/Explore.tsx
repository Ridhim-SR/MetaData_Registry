import { useEffect, useMemo, useRef, useState } from "react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { Link, Navigate, useNavigate, useSearchParams } from "react-router-dom";
import {
  listDatasets,
  searchRegistry,
  type CatalogFilterParams,
  type ColumnHit,
  type DatasetCard as Card,
  type DepartmentHit,
  type SearchResult,
  type TableHit,
} from "../api/registry";
import { Fragment } from "react";
import { ErrorBlock, Skeleton } from "../components/registry/StateBlocks";
import { CatBadge } from "../components/registry/CatBadge";
import { t, tNodes, useLanguage } from "../i18n";
import type { I18nKey } from "../i18n";
import { CAT_CATEGORIES, catLabel, formatUpdatedAt, humanizeRaw, normalizeClassification, readableTag } from "../utils/format";
import { useAuth } from "../contexts/AuthContext";

type Scope = "" | "departments" | "datasets" | "tables" | "columns";
type Sort = "relevance" | "updated" | "name";

/** Right preview panel ships later; this flag is the hook for it. */
const PREVIEW_PANEL_ENABLED = false;

const SORT_OPTIONS: Array<{ value: Sort; label: I18nKey }> = [
  { value: "relevance", label: "sortRelevance" },
  { value: "updated", label: "sortUpdated" },
  { value: "name", label: "sortName" },
];

const RPP_OPTIONS = [15, 30, 50];

export function ExplorePage() {
  useLanguage();
  const [params, setParams] = useSearchParams();
  const q = params.get("q") ?? "";
  const department = params.get("department") ?? "";
  const scopeParam = (params.get("scope") ?? "") as Scope;
  const [search, setSearch] = useState(q);
  const [scope, setScope] = useState<Scope>(scopeParam);
  const [deptSel, setDeptSel] = useState<string[]>([]);
  const [catSel, setCatSel] = useState<string[]>([]);
  const [tagSel, setTagSel] = useState<string[]>([]);
  const [factSel, setFactSel] = useState<Partial<Record<FactField, string[]>>>({});
  // Timeline: datasets whose years overlap this range (null = open end).
  const [yearFrom, setYearFrom] = useState<number | null>(null);
  const [yearTo, setYearTo] = useState<number | null>(null);
  const [sort, setSort] = useState<Sort>("relevance");
  const [rpp, setRpp] = useState(15);
  const [pages, setPages] = useState<Record<string, number>>({});
  const [deptFilterText, setDeptFilterText] = useState("");
  const [drawerOpen, setDrawerOpen] = useState(false);
  const { isAuthenticated } = useAuth();

  useEffect(() => {
    setSearch(q);
  }, [q]);
  useEffect(() => {
    setScope(scopeParam);
    setPages({});
  }, [scopeParam, q]);
  // Keep pagination at page 1 whenever filters/sort change so results stay visible.
  useEffect(() => {
    setPages({});
  }, [deptSel, catSel, tagSel, factSel, yearFrom, yearTo, sort, rpp]);

  // Department browsing moved to /departments/:slug; keep old links working.
  const deptRedirect = department && !q.trim()
    ? `/departments/${encodeURIComponent(department)}`
    : null;

  const trimmed = q.trim();
  const isSearch = trimmed.length > 0;

  const pageFor = (g: string) => pages[g] ?? 1;
  const pageCount = (total: number) => Math.max(1, Math.ceil(total / rpp));

  // Filtering, facet counts, sorting and paging all run in the API; the
  // page only sends the selection and renders the page it gets back.
  const filters: CatalogFilterParams = {
    department: deptSel.length ? deptSel : department ? [department] : undefined,
    classification: catSel,
    tag: tagSel,
    frequency: factSel.frequency,
    api: factSel.api,
    schema_source: factSel.schema_source,
    year_from: yearFrom,
    year_to: yearTo,
    sort,
    size: rpp,
  };

  // Search pages the open tab; "All" shows each group's first page. Every
  // group comes back with its total, so tab counts stay right on any tab.
  const searchPage = scope ? pageFor(scope) : 1;
  const searchQuery = useQuery({
    queryKey: ["registry-search", trimmed, filters, searchPage],
    queryFn: () => searchRegistry({ q: trimmed, ...filters, page: searchPage }),
    enabled: isSearch && !deptRedirect,
    retry: false,
    // While a filter or page changes, keep the current results (dimmed);
    // a new search term starts from the loader.
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === trimmed ? prev : undefined),
  });

  const browsePage = pageFor("datasets");
  const browseQuery = useQuery({
    queryKey: ["registry-datasets", filters, browsePage],
    queryFn: () => listDatasets({ ...filters, page: browsePage }),
    enabled: !isSearch && !deptRedirect,
    retry: false,
    placeholderData: keepPreviousData,
  });

  const data: SearchResult | undefined = searchQuery.data;
  const searching = searchQuery.isPending;
  const browsing = !isSearch && browseQuery.isPending;
  const refreshing = isSearch ? searchQuery.isPlaceholderData : browseQuery.isPlaceholderData;
  const facets = isSearch ? data?.facets : browseQuery.data?.facets;

  const toggleList = (list: string[], v: string, set: (next: string[]) => void) =>
    set(list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);

  const onSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const next = new URLSearchParams();
    if (search.trim()) next.set("q", search.trim());
    if (scope) next.set("scope", scope);
    if (department) next.set("department", department);
    setDeptSel([]);
    setCatSel([]);
    setTagSel([]);
    setFactSel({});
    setYearFrom(null);
    setYearTo(null);
    setPages({});
    setParams(next);
  };

  const onScopeChange = (value: Scope) => {
    setScope(value);
    setPages({});
    const next = new URLSearchParams(params);
    if (value) next.set("scope", value);
    else next.delete("scope");
    setParams(next);
  };

  const clearAllFilters = () => {
    setDeptSel([]);
    setCatSel([]);
    setTagSel([]);
    setFactSel({});
    setYearFrom(null);
    setYearTo(null);
    setPages({});
  };

  const hasFilters =
    deptSel.length > 0 || catSel.length > 0 || tagSel.length > 0 || Object.values(factSel).some((v) => v?.length) ||
    yearFrom !== null || yearTo !== null;

  // ---- this page of results, as returned by the API ----
  const filteredDatasets: Card[] = (isSearch ? data?.datasets.items : browseQuery.data?.items) ?? [];
  const filteredTables: TableHit[] = data?.tables.items ?? [];
  const filteredColumns: ColumnHit[] = data?.columns.items ?? [];
  const filteredDepartments: DepartmentHit[] = data?.departments.items ?? [];

  const cardsByDataset = useMemo(() => {
    const map = new Map<string, Card>();
    for (const c of filteredDatasets) map.set(c.dataset, c);
    return map;
  }, [filteredDatasets]);

  // ---- sidebar options from the API's facet counts ----
  const deptOptions = (facets?.department ?? []).map((d) => ({
    slug: d.value,
    display: d.label ?? d.value,
    count: d.count,
  }));
  const classificationOptions = (facets?.classification ?? []).map(({ value, count }) => {
    const name = CAT_CATEGORIES.find((c) => `CAT-${c.level}` === value)?.name;
    return { value, label: name ? `${value} · ${name}` : value, count };
  });
  // Tags (FieldTag.*, MDSF.*) show without their namespace; on a display
  // collision (FieldTag.PII vs MDSF.PII) the namespace is added back.
  const tagOptions = uniqueFilterLabels(
    (facets?.tags ?? [])
      .map(({ value, count }) => [value, count] as [string, number])
      .sort((a, b) => readableTag({ tagFQN: a[0], name: a[0] }).localeCompare(readableTag({ tagFQN: b[0], name: b[0] }))),
    (value) => readableTag({ tagFQN: value, name: value }),
  );
  const factOptions = Object.fromEntries(
    FACT_FIELDS.map(({ key }) => [
      key,
      (facets?.[key] ?? []).map(({ value, count }) => ({ value, label: factLabel(key, value), count })),
    ]),
  ) as Record<FactField, Array<{ value: string; label: string; count: number }>>;
  const timelineYearOptions = facets?.years
    ? Array.from({ length: facets.years.max - facets.years.min + 1 }, (_, i) => facets.years!.min + i)
    : [];

  const activeGroups: Scope[] =
    scope === "" ? ["departments", "datasets", "tables", "columns"] : [scope];

  const groupTotals: Record<Exclude<Scope, "">, number> = {
    departments: data?.departments.total ?? 0,
    datasets: data?.datasets.total ?? 0,
    tables: data?.tables.total ?? 0,
    columns: data?.columns.total ?? 0,
  };

  const filteredTotal =
    groupTotals.departments + groupTotals.datasets + groupTotals.tables + groupTotals.columns;

  const browseTotal = browseQuery.data?.total ?? 0;
  const browseDeptCount = browseQuery.data?.department_count ?? 0;
  const searchDeptCount = data?.department_count ?? 0;

  const multiDept = searchDeptCount > 1;

  // Query tokens used to highlight matched terms in result titles.
  const highlightTokens = useMemo(() => {
    if (!isSearch) return [];
    return [...new Set(trimmed.toLowerCase().split(/\s+/).filter((w) => w.length >= 2))];
  }, [trimmed, isSearch]);

  if (deptRedirect) {
    return <Navigate to={deptRedirect} replace />;
  }

  // Tabs for the search results (sidebar holds filters only now). The
  // Departments tab is hidden when its count is 0; other zero-count tabs
  // stay visible but muted.
  const visibleTabs: Array<{ value: Scope; label: string; count: number; icon: React.ReactNode }> = [
    { value: "", label: t("tabAll"), count: filteredTotal, icon: <AllIcon /> },
    ...(groupTotals.departments > 0
      ? [{ value: "departments" as Scope, label: t("tabDepartments"), count: groupTotals.departments, icon: <DeptIcon /> }]
      : []),
    { value: "datasets", label: t("tabDatasets"), count: groupTotals.datasets, icon: <DatabaseIcon /> },
    { value: "tables", label: t("tabTables"), count: groupTotals.tables, icon: <TableIcon /> },
    { value: "columns", label: t("tabColumns"), count: groupTotals.columns, icon: <ColumnsIcon /> },
  ];

  const tabRefs = useRef(new Map<string, HTMLButtonElement>());
  const handleTabKeyDown = (e: React.KeyboardEvent) => {
    const order = visibleTabs.map((tab) => tab.value);
    const idx = order.indexOf(scope);
    let next: Scope | null = null;
    if (e.key === "ArrowRight") next = order[(idx + 1) % order.length];
    else if (e.key === "ArrowLeft") next = order[(idx - 1 + order.length) % order.length];
    else if (e.key === "Home") next = order[0];
    else if (e.key === "End") next = order[order.length - 1];
    if (next !== null) {
      e.preventDefault();
      if (next !== scope) onScopeChange(next);
      requestAnimationFrame(() => tabRefs.current.get(next)?.focus());
    }
  };

  const panel = (
    <div>
      <div className="flex items-center justify-between">
        <h2 className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1rem" }}>
          {t("filters")}
        </h2>
        {hasFilters && (
          <button
            type="button"
            onClick={clearAllFilters}
            className="underline"
            style={{ color: "var(--blue-700)", fontSize: "0.875rem", background: "none", border: "none", cursor: "pointer" }}
          >
            {t("clearAll")}
          </button>
        )}
      </div>

      <FilterGroup title={t("classificationFilter")}>
        <FilterChecklist
          options={classificationOptions}
          selected={catSel}
          onToggle={(value) => toggleList(catSel, value, setCatSel)}
        />
      </FilterGroup>

      <FilterGroup title={t("filterTags")}>
        {tagOptions.length > 0 ? (
          <FilterChecklist
            options={tagOptions}
            selected={tagSel}
            onToggle={(value) => toggleList(tagSel, value, setTagSel)}
            searchLabel={t("searchTags")}
          />
        ) : (
          <p className="mt-2" style={{ fontSize: "0.875rem", color: "var(--text-muted)" }}>{t("noTagsInResults")}</p>
        )}
      </FilterGroup>

      {FACT_FIELDS.filter(({ key }) => factOptions[key].length > 0).map(({ key, label }) => (
        <FilterGroup key={key} title={label()}>
          <FilterChecklist
            options={factOptions[key]}
            selected={factSel[key] ?? []}
            onToggle={(value) =>
              toggleList(factSel[key] ?? [], value, (next) => setFactSel((prev) => ({ ...prev, [key]: next })))
            }
          />
        </FilterGroup>
      ))}

      <FilterGroup title={t("filterDepartment")}>
      {deptOptions.length > 4 && (
        <input
          type="search"
          value={deptFilterText}
          onChange={(e) => setDeptFilterText(e.target.value)}
          placeholder={`${t("searchDepartments")}…`}
          aria-label={t("searchDepartments")}
          className="mt-2 w-full"
          style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem" }}
        />
      )}
      {deptSel.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1" aria-label={t("selectedDepartments")}>
          {deptSel.map((slug) => {
            const opt = deptOptions.find((d) => d.slug === slug);
            return (
              <button
                key={slug}
                type="button"
                onClick={() => toggleList(deptSel, slug, setDeptSel)}
                aria-label={t("removeDeptFilter", { name: humanizeRaw(opt?.display ?? slug) })}
                className="inline-flex items-center gap-1 rounded-full px-2 py-0.5"
                style={{ background: "var(--blue-50)", color: "var(--navy-900)", fontSize: "0.8125rem", border: "1px solid var(--border)", cursor: "pointer" }}
              >
                {humanizeRaw(opt?.display ?? slug)} ×
              </button>
            );
          })}
        </div>
      )}
      <ul className="mt-2 max-h-56 space-y-1 overflow-y-auto pl-1">
        {deptOptions
          .filter((d) => d.display.toLowerCase().includes(deptFilterText.trim().toLowerCase()))
          .map((d) => (
            <li key={d.slug}>
              <label className="flex cursor-pointer items-center gap-2" style={{ minHeight: "32px", fontSize: "0.9375rem", color: "var(--text)" }}>
                <input
                  className="shrink-0"
                  type="checkbox"
                  checked={deptSel.includes(d.slug)}
                  onChange={() => toggleList(deptSel, d.slug, setDeptSel)}
                />
                <span className="flex-1">
                  {humanizeRaw(d.display)} <FilterCount count={d.count} />
                </span>
              </label>
            </li>
          ))}
        {deptOptions.length === 0 && (
          <li style={{ fontSize: "0.875rem", color: "var(--text-muted)" }}>{t("noDeptsInResults")}</li>
        )}
      </ul>
      </FilterGroup>
    </div>
  );

  return (
    <div className="page-container mx-auto w-full px-4 py-8 pb-12 sm:px-6 lg:px-8" style={{ maxWidth: 1360 }}>
      <h1 className="font-bold" style={{ color: "var(--navy-900)", fontSize: "clamp(2rem, 4vw, 2.5rem)", lineHeight: 1.2 }}>
        {t("exploreTitle")}
      </h1>
      <p className="mt-1 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
        {t("exploreSubtitle")}
      </p>

      <form onSubmit={onSubmit} role="search" className="mt-4 flex w-full flex-col gap-2 sm:flex-row">
        <div className="relative min-w-64 flex-1">
          <label htmlFor="catalog-search" className="sr-only">
            {t("exploreSearchLabel")}
          </label>
          <span
            aria-hidden="true"
            style={{
              position: "absolute",
              left: "0.75rem",
              top: "50%",
              transform: "translateY(-50%)",
              display: "inline-flex",
              color: "var(--text-muted)",
              pointerEvents: "none",
            }}
          >
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.75">
              <circle cx="7" cy="7" r="5" />
              <path d="M11 11l3.5 3.5" />
            </svg>
          </span>
          <input
            id="catalog-search"
            type="search"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape" && search) setSearch("");
            }}
            placeholder={t("exploreSearchPlaceholder")}
            className="w-full"
            style={{
              border: "1px solid var(--border)",
              borderRadius: 6,
              padding: "0.625rem 0.75rem",
              paddingLeft: "2.25rem",
              paddingRight: search ? "2rem" : undefined,
              fontSize: "1rem",
              color: "var(--text)",
              background: "var(--bg)",
              width: "100%",
            }}
          />
          {search && (
            <button
              type="button"
              onClick={() => setSearch("")}
              aria-label={t("clearSearch")}
              style={{
                position: "absolute",
                right: "0.5rem",
                top: "50%",
                transform: "translateY(-50%)",
                background: "none",
                border: "none",
                cursor: "pointer",
                color: "var(--text-muted)",
                fontSize: "1rem",
                padding: "0 0.25rem",
              }}
            >
              ✕
            </button>
          )}
        </div>
        <button type="submit" className="btn-primary" style={{ fontSize: "0.9375rem" }}>
          {t("search")}
        </button>
      </form>

      <button
        type="button"
        onClick={() => setDrawerOpen(true)}
        className="btn-secondary filters-toggle mt-4"
        style={{ fontSize: "0.9375rem" }}
        aria-haspopup="dialog"
      >
        {t("filters")}{hasFilters ? " •" : ""}
      </button>

      <div className="mt-6 flex items-start gap-6" style={{ minHeight: "50vh" }}>
        <aside
          aria-label={t("searchFilters")}
          className="hidden w-64 shrink-0 lg:block"
          style={{ width: 250 }}
        >
          {panel}
        </aside>

        {drawerOpen && (
          <div role="dialog" aria-modal="true" aria-label={t("filters")} className="lg:hidden"
            style={{ position: "fixed", inset: 0, zIndex: 60 }}>
            <div
              aria-hidden
              onClick={() => setDrawerOpen(false)}
              style={{ position: "absolute", inset: 0, background: "rgba(0,0,0,0.4)" }}
            />
            <div style={{
              position: "absolute", top: 0, bottom: 0, left: 0, width: "85%", maxWidth: 340,
              background: "var(--bg)", borderRight: "1px solid var(--border)",
              padding: "1rem", overflowY: "auto",
            }}>
              <div className="mb-3 flex items-center justify-between">
                <span className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1rem" }}>{t("filters")}</span>
                <button
                  type="button"
                  onClick={() => setDrawerOpen(false)}
                  className="btn-secondary"
                  style={{ padding: "0.25rem 0.75rem", fontSize: "0.875rem" }}
                >
                  {t("close")}
                </button>
              </div>
              {panel}
            </div>
          </div>
        )}

        <div
          className="min-w-0 flex-1"
          aria-busy={refreshing}
          style={{ opacity: refreshing ? 0.6 : 1, transition: "opacity 0.15s" }}
        >
          {!isSearch && browsing && (
            <div className="grid grid-cols-1 gap-4" role="status" aria-label={t("datasetsLoading")}>
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-28" />
              ))}
            </div>
          )}

          {!isSearch && !browsing && browseQuery.error && (
            <ErrorBlock
              message={t("statsError")}
              onRetry={() => browseQuery.refetch()}
            />
          )}

          {!isSearch && !browsing && !browseQuery.error && (
            <div>
              <div className="flex flex-wrap items-center gap-3">
                <h2 className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1.25rem" }} role="status">
                  {t(browseTotal === 1 ? "resultCountOne" : "resultCountOther", { count: browseTotal })}
                  {browseDeptCount > 0 && (
                    <span className="font-normal" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
                      {" "}· {t(browseDeptCount === 1 ? "acrossDeptsOne" : "acrossDeptsOther", { count: browseDeptCount })}
                    </span>
                  )}
                </h2>
                <div className="ml-auto flex flex-wrap items-center gap-2">
                  <label htmlFor="browse-sort" className="sr-only">{t("sortDatasets")}</label>
                  <select
                    id="browse-sort"
                    value={sort}
                    onChange={(e) => setSort(e.target.value as Sort)}
                    style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem", background: "var(--bg)" }}
                  >
                    {SORT_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{t(o.label)}</option>
                    ))}
                  </select>
                  <TimelineRange
                    idPrefix="browse-timeline"
                    years={timelineYearOptions}
                    from={yearFrom}
                    to={yearTo}
                    onFrom={setYearFrom}
                    onTo={setYearTo}
                  />
                  <label htmlFor="browse-rpp" className="sr-only">{t("perPageLabel")}</label>
                  <select
                    id="browse-rpp"
                    value={rpp}
                    onChange={(e) => { setRpp(Number(e.target.value)); setPages({}); }}
                    style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem", background: "var(--bg)" }}
                  >
                    {RPP_OPTIONS.map((n) => (
                      <option key={n} value={n}>{t("perPage", { n })}</option>
                    ))}
                  </select>
                </div>
              </div>

              {filteredDatasets.length > 0 ? (
                <GroupSection
                  title={t("tabDatasets")}
                  page={pageFor("datasets")}
                  pages={pageCount(browseTotal)}
                  onPage={(p) => setPages((prev) => ({ ...prev, datasets: p }))}
                >
                  <ul style={{ display: "flex", flexDirection: "column", gap: "12px", listStyle: "none", margin: 0, padding: 0 }}>
                    {filteredDatasets.map((c) => (
                      <DatasetRow key={c.dataset} card={c} tokens={[]} />
                    ))}
                  </ul>
                </GroupSection>
              ) : (
                <div className="mt-4">
                  <h3 className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1.125rem" }}>
                    {t("noDatasetsFound")}
                  </h3>
                  <p className="mt-1" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
                    {t("tryDifferent")}
                  </p>
                  {(hasFilters || q) && (
                    <button
                      type="button"
                      onClick={clearAllFilters}
                      className="btn-secondary mt-3"
                      style={{ fontSize: "0.875rem" }}
                    >
                      {t("clearFilters")}
                    </button>
                  )}
                </div>
              )}

              {!isAuthenticated && filteredDatasets.length > 0 && (
                <p className="mt-6" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
                  {t("someHidden")}{" "}
                  {tNodes("signInToSee", {
                    link: (
                      <Link to="/login" className="font-medium" style={{ color: "var(--blue-700)" }}>
                        {t("signInLink")}
                      </Link>
                    ),
                  })}
                </p>
              )}
            </div>
          )}

          {isSearch && searching && (
            <div className="grid grid-cols-1 gap-4" role="status" aria-label={t("loadingResults")}>
              {[0, 1, 2].map((i) => (
                <Skeleton key={i} className="h-28" />
              ))}
            </div>
          )}

          {isSearch && !searching && searchQuery.error && (
            <ErrorBlock
              message={t("statsError")}
              onRetry={() => searchQuery.refetch()}
            />
          )}

          {isSearch && !searching && !searchQuery.error && (data?.total ?? 0) === 0 && !hasFilters && (
            <div>
              <h2 className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1.25rem" }}>
                {t("noResultsFor", { q: trimmed })}
              </h2>
              <ul className="mt-3 list-disc space-y-2 pl-5" style={{ color: "var(--text)", fontSize: "0.9375rem" }}>
                <li>
                  {tNodes("tryBroaderHint", { term: (
                  <button
                    type="button"
                    className="font-medium underline"
                    style={{ color: "var(--blue-700)", background: "none", border: "none", cursor: "pointer", padding: 0, fontSize: "inherit" }}
                    onClick={() => {
                      const broader = trimmed.split(/\s+/)[0];
                      setSearch(broader);
                      const next = new URLSearchParams(params);
                      next.set("q", broader);
                      setParams(next);
                    }}
                  >
                    “{trimmed.split(/\s+/)[0]}”
                  </button>
                  ) })}
                </li>
                <li>
                  {tNodes("browseDeptsHint", {
                    link: (
                      <Link to="/departments" style={{ color: "var(--blue-700)" }} className="font-medium underline">
                        {t("browseDepartments")}
                      </Link>
                    ),
                  })}
                </li>
                {!isAuthenticated && (
                  <li>
                    {tNodes("signInToSee", {
                      link: (
                        <Link to="/login" style={{ color: "var(--blue-700)" }} className="font-medium underline">
                          {t("signInLink")}
                        </Link>
                      ),
                    })}
                  </li>
                )}
              </ul>
            </div>
          )}

          {isSearch && !searching && !searchQuery.error && ((data?.total ?? 0) > 0 || hasFilters) && (
            <div>
              <div className="flex flex-wrap items-center gap-3">
                <h2 className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1.25rem" }} role="status">
                  {t(filteredTotal === 1 ? "resultsForOne" : "resultsForOther", { count: filteredTotal, q: trimmed })}
                  {searchDeptCount > 0 && (
                    <span className="font-normal" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
                      {" "}· {t(searchDeptCount === 1 ? "acrossDeptsOne" : "acrossDeptsOther", { count: searchDeptCount })}
                    </span>
                  )}
                </h2>
                <div className="ml-auto flex flex-wrap items-center gap-2">
                  <label htmlFor="sort" className="sr-only">{t("sortResults")}</label>
                  <select
                    id="sort"
                    value={sort}
                    onChange={(e) => setSort(e.target.value as Sort)}
                    style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem", background: "var(--bg)" }}
                  >
                    {SORT_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{t(o.label)}</option>
                    ))}
                  </select>
                  <TimelineRange
                    idPrefix="timeline"
                    years={timelineYearOptions}
                    from={yearFrom}
                    to={yearTo}
                    onFrom={setYearFrom}
                    onTo={setYearTo}
                  />
                  <label htmlFor="rpp" className="sr-only">{t("perPageLabel")}</label>
                  <select
                    id="rpp"
                    value={rpp}
                    onChange={(e) => { setRpp(Number(e.target.value)); setPages({}); }}
                    style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem", background: "var(--bg)" }}
                  >
                    {RPP_OPTIONS.map((n) => (
                      <option key={n} value={n}>{t("perPage", { n })}</option>
                    ))}
                  </select>
                </div>
              </div>

              {filteredTotal > 0 && (
                <div
                  role="tablist"
                  aria-label={t("resultTypes")}
                  onKeyDown={handleTabKeyDown}
                  className="mt-4 flex gap-1"
                  style={{ overflowX: "auto", flexWrap: "nowrap", borderBottom: "1px solid var(--border)" }}
                >
                  {visibleTabs.map((tab) => {
                    const active = scope === tab.value;
                    const muted = !active && tab.count === 0;
                    return (
                      <button
                        key={tab.value || "all"}
                        ref={(el) => {
                          if (el) tabRefs.current.set(tab.value, el);
                          else tabRefs.current.delete(tab.value);
                        }}
                        type="button"
                        role="tab"
                        aria-selected={active}
                        tabIndex={active ? 0 : -1}
                        onClick={() => onScopeChange(tab.value)}
                        onMouseEnter={(e) => {
                          if (!active) e.currentTarget.style.background = "var(--bg-alt)";
                        }}
                        onMouseLeave={(e) => {
                          e.currentTarget.style.background = "";
                        }}
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: "0.4rem",
                          background: "none",
                          border: "none",
                          borderBottom: active ? "2px solid var(--blue-700)" : "2px solid transparent",
                          padding: "0.5rem 0.75rem",
                          fontSize: "0.9375rem",
                          fontWeight: active ? 500 : 400,
                          color: active ? "var(--blue-700)" : muted ? "var(--text-muted)" : "var(--text)",
                          cursor: "pointer",
                          whiteSpace: "nowrap",
                        }}
                      >
                        <span aria-hidden="true" style={{ display: "inline-flex" }}>
                          {tab.icon}
                        </span>
                        {tab.label}{" "}
                        <span
                          style={{
                            fontSize: "0.75rem",
                            fontWeight: 600,
                            borderRadius: 999,
                            padding: "0.05rem 0.5rem",
                            background: "var(--bg-alt)",
                            border: "1px solid var(--border)",
                            color: "var(--text-muted)",
                          }}
                        >
                          {tab.count}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}

              {activeGroups.includes("departments") && groupTotals.departments > 0 && (
                <GroupSection
                  title={t("tabDepartments")}
                  icon={<DeptIcon />}
                  count={groupTotals.departments}
                  hideTitle={scope !== ""}
                  viewAll={scope === "" ? {
                    text: t("viewAllCount", { count: String(groupTotals.departments) }),
                    onClick: () => onScopeChange("departments"),
                    total: groupTotals.departments,
                    shown: filteredDepartments.length,
                  } : undefined}
                  hidePager={scope === ""}
                  page={pageFor("departments")}
                  pages={pageCount(groupTotals.departments)}
                  onPage={(p) => setPages((prev) => ({ ...prev, departments: p }))}
                >
                  <ul className="space-y-0">
                    {filteredDepartments.map((d) => (
                      <li
                        key={d.slug}
                        className="py-3"
                        style={{ borderBottom: "1px solid var(--border)" }}
                      >
                        <p style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>{t("filterDepartment")}</p>
                        <Link
                          to={`/departments/${encodeURIComponent(d.slug)}`}
                          style={{ color: "var(--blue-700)", fontSize: "1.0625rem", fontWeight: 600 }}
                        >
                          {humanizeRaw(d.display_name)}
                        </Link>
                        <p className="mt-0.5" style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
                          {t(d.dataset_count === 1 ? "datasetCountOne" : "datasetCountOther", { count: d.dataset_count })}
                        </p>
                      </li>
                    ))}
                  </ul>
                </GroupSection>
              )}

              {activeGroups.includes("datasets") && groupTotals.datasets > 0 && (
                <GroupSection
                  title={t("tabDatasets")}
                  icon={<DatabaseIcon />}
                  count={groupTotals.datasets}
                  hideTitle={scope !== ""}
                  hidePager={scope === ""}
                  viewAll={scope === "" ? {
                    text: t("viewAllCount", { count: String(groupTotals.datasets) }),
                    onClick: () => onScopeChange("datasets"),
                    total: groupTotals.datasets,
                    shown: filteredDatasets.length,
                  } : undefined}
                  page={pageFor("datasets")}
                  pages={pageCount(groupTotals.datasets)}
                  onPage={(p) => setPages((prev) => ({ ...prev, datasets: p }))}
                >
                  <ul style={{ display: "flex", flexDirection: "column", gap: "12px", listStyle: "none", margin: 0, padding: 0 }}>
                    {filteredDatasets.map((c) => (
                      <DatasetRow key={c.dataset} card={c} tokens={highlightTokens} />
                    ))}
                  </ul>
                </GroupSection>
              )}

              {activeGroups.includes("tables") && groupTotals.tables > 0 && (
                <GroupSection
                  title={t("tabTables")}
                  icon={<TableIcon />}
                  count={groupTotals.tables}
                  hideTitle={scope !== ""}
                  viewAll={scope === "" ? {
                    text: t("viewAllCount", { count: String(groupTotals.tables) }),
                    onClick: () => onScopeChange("tables"),
                    total: groupTotals.tables,
                    shown: Math.min(5, filteredTables.length),
                  } : undefined}
                  hidePager={scope === ""}
                  page={pageFor("tables")}
                  pages={pageCount(groupTotals.tables)}
                  onPage={(p) => setPages((prev) => ({ ...prev, tables: p }))}
                >
                  <ul style={{ display: "flex", flexDirection: "column", gap: "8px", listStyle: "none", margin: 0, padding: 0 }}>
                    {(scope === "" ? filteredTables.slice(0, 5) : filteredTables).map((hit) => (
                      <TableResultCard
                        key={hit.fullyQualifiedName ?? hit.id}
                        hit={hit}
                        datasetDisplay={hit.dataset ? humanizeRaw(datasetName(hit.dataset, cardsByDataset)) : ""}
                        deptDisplay={hit.department_display ?? hit.department ?? null}
                        multiDept={multiDept}
                        tokens={highlightTokens}
                      />
                    ))}
                  </ul>
                </GroupSection>
              )}

              {activeGroups.includes("columns") && groupTotals.columns > 0 && (
                <GroupSection
                  title={t("tabColumns")}
                  icon={<ColumnsIcon />}
                  count={groupTotals.columns}
                  hideTitle={scope !== ""}
                  viewAll={scope === "" ? {
                    text: t("viewAllCount", { count: String(groupTotals.columns) }),
                    onClick: () => onScopeChange("columns"),
                    total: groupTotals.columns,
                    shown: Math.min(6, filteredColumns.length),
                  } : undefined}
                  hidePager={scope === ""}
                  page={pageFor("columns")}
                  pages={pageCount(groupTotals.columns)}
                  onPage={(p) => setPages((prev) => ({ ...prev, columns: p }))}
                >
                  <ul
                    className="grid grid-cols-1 sm:grid-cols-2"
                    style={{ gap: "12px", listStyle: "none", margin: 0, padding: 0 }}
                  >
                    {(scope === "" ? filteredColumns.slice(0, 6) : filteredColumns).map((c, i) => (
                      <ColumnResultCard
                        key={`${c.dataset}-${c.table}-${c.name}-${i}`}
                        col={c}
                        datasetDisplay={c.dataset ? humanizeRaw(datasetName(c.dataset, cardsByDataset)) : ""}
                        deptDisplay={c.dataset ? cardsByDataset.get(c.dataset)?.department_display ?? null : null}
                        multiDept={multiDept}
                        tokens={highlightTokens}
                      />
                    ))}
                  </ul>
                </GroupSection>
              )}

              {filteredTotal === 0 && (
                <div className="mt-4">
                  <h3 className="font-semibold" style={{ color: "var(--navy-900)", fontSize: "1.125rem" }}>
                    {t("noDatasetsFound")}
                  </h3>
                  <p className="mt-1" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
                    {t("tryDifferent")}
                  </p>
                  {hasFilters && (
                    <button
                      type="button"
                      onClick={clearAllFilters}
                      className="btn-secondary mt-3"
                      style={{ fontSize: "0.875rem" }}
                    >
                      {t("clearFilters")}
                    </button>
                  )}
                </div>
              )}

              {!isAuthenticated && (
                <p className="mt-6" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
                  {t("someHidden")}{" "}
                  {tNodes("signInToSee", {
                    link: (
                      <Link to="/login" className="font-medium" style={{ color: "var(--blue-700)" }}>
                        {t("signInLink")}
                      </Link>
                    ),
                  })}
                </p>
              )}
            </div>
          )}
        </div>

        {PREVIEW_PANEL_ENABLED && (
          <aside aria-label="Preview" style={{ width: 320 }}>
            {/* Right preview panel hook: render dataset preview here when enabled. */}
          </aside>
        )}
      </div>
    </div>
  );
}

function datasetName(fqn: string, cards: Map<string, Card>): string {
  return cards.get(fqn)?.name ?? fqn.split(".").slice(-1)[0];
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Wrap query-term occurrences in <mark> (accent tint); otherwise plain text. */
function Highlight({ text, tokens }: { text: string; tokens: string[] }) {
  const active = tokens.filter(Boolean);
  if (!text || active.length === 0) return <>{text}</>;
  let re: RegExp;
  try {
    re = new RegExp(`(${active.map(escapeRegExp).join("|")})`, "gi");
  } catch {
    return <>{text}</>;
  }
  const parts: Array<{ text: string; hit: boolean }> = [];
  let last = 0;
  let m: RegExpExecArray | null;
  re.lastIndex = 0;
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) parts.push({ text: text.slice(last, m.index), hit: false });
    parts.push({ text: m[0], hit: true });
    last = m.index + m[0].length;
    if (m[0].length === 0) re.lastIndex += 1;
  }
  if (last < text.length) parts.push({ text: text.slice(last), hit: false });
  return (
    <>
      {parts.map((p, i) =>
        p.hit ? (
          <mark
            key={i}
            style={{ background: "var(--blue-50)", color: "inherit", borderRadius: 2, padding: "0 1px" }}
          >
            {p.text}
          </mark>
        ) : (
          <span key={i}>{p.text}</span>
        ),
      )}
    </>
  );
}

/** Cut a long breadcrumb segment from the left; full value stays in title. */
function truncateLeft(value: string, max = 26): string {
  if (value.length <= max) return value;
  return `…${value.slice(value.length - max + 1)}`;
}

function ChevronSeparator() {
  return (
    <li aria-hidden="true" style={{ display: "inline-flex", color: "var(--text-muted)" }}>
      <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2">
        <path d="M6 4l4 4-4 4" />
      </svg>
    </li>
  );
}

/** Breadcrumb path with chevron separators (never "/" or ">" text). */
function Crumbs({
  trail,
  fullPath,
}: {
  trail: Array<{ label: React.ReactNode; to?: string | null; title?: string }>;
  fullPath?: string;
}) {
  return (
    <nav aria-label={t("breadcrumbLocation")} title={fullPath}>
      <ol
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: "0.25rem",
          listStyle: "none",
          margin: 0,
          padding: 0,
        }}
      >
        {trail.map((seg, i) => (
          <Fragment key={i}>
            <li style={{ minWidth: 0 }}>
              {seg.to ? (
                <Link
                  to={seg.to}
                  title={seg.title}
                  style={{ color: "var(--blue-700)", fontSize: "0.875rem", fontWeight: 600 }}
                >
                  {seg.label}
                </Link>
              ) : (
                <span title={seg.title} style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
                  {seg.label}
                </span>
              )}
            </li>
            {i < trail.length - 1 && <ChevronSeparator />}
          </Fragment>
        ))}
      </ol>
    </nav>
  );
}

function DeptIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true" style={{ flexShrink: 0 }}>
      <path d="M2 6.5L8 2.5l6 4" />
      <path d="M3 6.5V12M6.5 6.5V12M9.5 6.5V12M13 6.5V12" />
      <path d="M2 13.5h12" />
    </svg>
  );
}

function DatabaseIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true" style={{ flexShrink: 0 }}>
      <ellipse cx="8" cy="3.5" rx="5.5" ry="2" />
      <path d="M2.5 3.5v9c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2v-9" />
      <path d="M2.5 8c0 1.1 2.5 2 5.5 2s5.5-.9 5.5-2" />
    </svg>
  );
}

function TableIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true" style={{ flexShrink: 0 }}>
      <rect x="1.5" y="2.5" width="13" height="11" rx="1.5" />
      <path d="M1.5 6h13M1.5 10h13M6 6v7" />
    </svg>
  );
}

function ColumnsIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true" style={{ flexShrink: 0 }}>
      <rect x="2" y="2" width="12" height="12" rx="2" />
      <path d="M6 2v12M10 2v12" />
    </svg>
  );
}

function AllIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true" style={{ flexShrink: 0 }}>
      <rect x="2" y="2" width="5" height="5" rx="1" />
      <rect x="9" y="2" width="5" height="5" rx="1" />
      <rect x="2" y="9" width="5" height="5" rx="1" />
      <rect x="9" y="9" width="5" height="5" rx="1" />
    </svg>
  );
}

const MONO_FONT = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";

function tableUrl(dataset: string | undefined, table: string | undefined, column?: string): string | null {
  if (!dataset || !table) return null;
  const base = `/datasets/${encodeURIComponent(dataset)}/tables/${encodeURIComponent(table)}`;
  return column ? `${base}?column=${encodeURIComponent(column)}` : base;
}

type FactField = "frequency" | "api" | "schema_source";

/** Dataset-fact filter groups in the sidebar (Timeline sits next to sort). */
const FACT_FIELDS: Array<{ key: FactField; label: () => string }> = [
  { key: "frequency", label: () => t("factFrequency") },
  { key: "api", label: () => t("apiAvailable") },
  { key: "schema_source", label: () => t("factSchemaSource") },
];

function factLabel(field: FactField, value: string): string {
  return field === "api" ? t(value === "yes" ? "yes" : "no") : value;
}

/** Timeline filter: datasets whose years overlap From..To. */
function TimelineRange({
  years, from, to, onFrom, onTo, idPrefix,
}: {
  years: number[];
  from: number | null;
  to: number | null;
  onFrom: (y: number | null) => void;
  onTo: (y: number | null) => void;
  idPrefix: string;
}) {
  if (years.length === 0) return null;
  const style: React.CSSProperties = {
    border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem", background: "var(--bg)",
  };
  return (
    <div className="flex items-center gap-1" role="group" aria-label={t("timeline")} style={{ fontSize: "0.875rem", color: "var(--text-muted)" }}>
      <span>{t("timeline")}</span>
      <label htmlFor={`${idPrefix}-from`} className="sr-only">{t("yearFromLabel")}</label>
      <select id={`${idPrefix}-from`} value={from ?? ""} onChange={(e) => onFrom(e.target.value ? Number(e.target.value) : null)} style={style}>
        <option value="">{t("yearFrom")}</option>
        {years.filter((y) => to === null || y <= to).map((y) => <option key={y} value={y}>{y}</option>)}
      </select>
      <span aria-hidden="true">–</span>
      <label htmlFor={`${idPrefix}-to`} className="sr-only">{t("yearToLabel")}</label>
      <select id={`${idPrefix}-to`} value={to ?? ""} onChange={(e) => onTo(e.target.value ? Number(e.target.value) : null)} style={style}>
        <option value="">{t("yearTo")}</option>
        {years.filter((y) => from === null || y >= from).map((y) => <option key={y} value={y}>{y}</option>)}
      </select>
    </div>
  );
}

/** Sidebar filter section that folds away under its heading. */
function FilterGroup({ title, children, defaultOpen = true }: { title: string; children: React.ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section className="mt-3 pb-2" style={{ borderBottom: "1px solid var(--border)" }}>
      <h3>
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
          className="flex w-full items-center justify-between font-semibold"
          style={{ color: "var(--navy-900)", fontSize: "0.9375rem", background: "none", border: "none", cursor: "pointer", padding: "0.25rem 0" }}
        >
          {title}
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true"
            style={{ transform: open ? "rotate(180deg)" : undefined, transition: "transform 0.15s" }}>
            <path d="M4 6l4 4 4-4" />
          </svg>
        </button>
      </h3>
      {open && children}
    </section>
  );
}

function FilterCount({ count }: { count: number }) {
  return <span style={{ color: "var(--blue-700)", fontWeight: 600 }}>({count})</span>;
}

/** Display labels for one filter group with collision disambiguation. */
function uniqueFilterLabels(
  entries: Array<[string, number]>,
  labelOf: (value: string) => string,
): Array<{ value: string; label: string; count: number }> {
  const labels = entries.map(([value]) => labelOf(value));
  const seen = new Set<string>();
  const dupes = new Set<string>();
  for (const label of labels) {
    if (seen.has(label)) dupes.add(label);
    else seen.add(label);
  }
  return entries.map(([value, count], i) => ({
    value,
    count,
    label: dupes.has(labels[i]) && value.includes(".") ? `${labels[i]} (${value.split(".")[0]})` : labels[i],
  }));
}

/** Lowercase, with "_", "-" and "/" read as spaces, so "banking info" finds "Banking_Information". */
const normalizeFilterText = (s: string) => s.toLowerCase().replace(/[_/-]+/g, " ").replace(/\s+/g, " ").trim();

function FilterChecklist({
  options, selected, onToggle, searchLabel,
}: {
  options: Array<{ value: string; label: string; count: number }>;
  selected: string[];
  onToggle: (value: string) => void;
  /** When set, a search box above the list filters options by label. */
  searchLabel?: string;
}) {
  useLanguage();
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const needle = normalizeFilterText(query);
  const matches = needle ? options.filter((o) => normalizeFilterText(o.label).includes(needle)) : options;
  // While searching, show every match; the 5-item fold is only for browsing.
  const visible = expanded || needle ? matches : matches.slice(0, 5);
  return (
    <>
      {searchLabel && options.length > 5 && (
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder={`${searchLabel}…`}
          aria-label={searchLabel}
          className="mt-2 w-full"
          style={{ border: "1px solid var(--border)", borderRadius: 6, padding: "0.35rem 0.6rem", fontSize: "0.875rem" }}
        />
      )}
      {needle && matches.length === 0 && (
        <p className="mt-2" style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
          {t("noMatchesFor", { q: query.trim() })}
        </p>
      )}
      <ul className="mt-2 max-h-48 space-y-1 overflow-y-auto pl-1">
        {visible.map(({ value, label, count }) => (
          <li key={value}>
            <label className="flex cursor-pointer items-center gap-2" style={{ minHeight: "32px", fontSize: "0.9375rem", color: "var(--text)" }}>
              <input
                className="shrink-0"
                type="checkbox"
                checked={selected.includes(value)}
                onChange={() => onToggle(value)}
              />
              <span className="flex-1" style={{ overflowWrap: "anywhere" }}>
                {label} <FilterCount count={count} />
              </span>
            </label>
          </li>
        ))}
      </ul>
      {!needle && options.length > 5 && (
        <button
          type="button"
          onClick={() => setExpanded((v) => !v)}
          className="mt-1 font-medium"
          style={{ color: "var(--blue-700)", background: "none", border: "none", cursor: "pointer", fontSize: "0.875rem", padding: 0 }}
        >
          {expanded ? t("showLess") : t("showMore")}
        </button>
      )}
    </>
  );
}

function ClickableLi({
  url, children, className, itemStyle,
}: {
  url: string | null;
  children: React.ReactNode;
  className?: string;
  itemStyle?: React.CSSProperties;
}) {
  const navigate = useNavigate();
  if (!url) {
    return (
      <li className={className} style={itemStyle}>
        {children}
      </li>
    );
  }
  return (
    <li
      role="link"
      tabIndex={0}
      aria-label={t("openTableDetails")}
      className={className}
      style={{ ...itemStyle, cursor: "pointer" }}
      onClick={() => navigate(url)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          navigate(url);
        }
      }}
      onMouseEnter={(e) => {
        e.currentTarget.style.background = "var(--bg-alt)";
      }}
      onMouseLeave={(e) => {
        e.currentTarget.style.background = "";
      }}
    >
      {children}
    </li>
  );
}

function Pager({
  page, pages, onPage,
}: {
  page: number;
  pages: number;
  onPage: (p: number) => void;
}) {
  const safePage = Math.min(page, pages);
  return (
    <div className="ml-auto flex items-center gap-2" style={{ fontSize: "0.875rem", color: "var(--text-muted)" }}>
      <button
        type="button"
        disabled={safePage <= 1}
        onClick={() => onPage(safePage - 1)}
        className="btn-secondary"
        style={{ padding: "0.2rem 0.7rem", fontSize: "0.875rem" }}
      >
        {t("pagePrev")}
      </button>
      <span>{t("pageOf", { page: safePage, pages })}</span>
      <button
        type="button"
        disabled={safePage >= pages}
        onClick={() => onPage(safePage + 1)}
        className="btn-secondary"
        style={{ padding: "0.2rem 0.7rem", fontSize: "0.875rem" }}
      >
        {t("pageNext")}
      </button>
    </div>
  );
}

function GroupSection({
  title, icon, count, page, pages, onPage, children, hideTitle = false, viewAll, hidePager = false,
}: {
  title: string;
  icon?: React.ReactNode;
  count?: number | null;
  page: number;
  pages: number;
  onPage: (p: number) => void;
  children: React.ReactNode;
  hideTitle?: boolean;
  /** Rendered right-aligned, only when total exceeds what is shown. */
  viewAll?: { text: string; onClick: () => void; total: number; shown: number } | null;
  hidePager?: boolean;
}) {
  const showViewAll = Boolean(viewAll && viewAll.total > viewAll.shown);
  return (
    <section aria-label={title} className="mt-8">
      {!hideTitle && (
        <div className="flex flex-wrap items-center gap-3">
          <h2
            className="font-semibold"
            style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem", color: "var(--navy-900)", fontSize: "1.125rem" }}
          >
            {icon && (
              <span aria-hidden="true" style={{ display: "inline-flex" }}>
                {icon}
              </span>
            )}
            {title}
            {count !== null && count !== undefined && (
              <span style={{ color: "var(--text-muted)", fontSize: "0.9375rem", fontWeight: 400 }}>
                {count}
              </span>
            )}
          </h2>
          <div className="ml-auto flex flex-wrap items-center gap-3">
            {showViewAll && viewAll && (
              <button
                type="button"
                onClick={viewAll.onClick}
                className="font-semibold"
                style={{ color: "var(--blue-700)", background: "none", border: "none", cursor: "pointer", fontSize: "1rem", whiteSpace: "nowrap" }}
              >
                {viewAll.text}
              </button>
            )}
            {!hidePager && pages > 1 && <Pager page={page} pages={pages} onPage={onPage} />}
          </div>
        </div>
      )}
      {hideTitle && !hidePager && pages > 1 && (
        <div className="flex items-center justify-end">
          <Pager page={page} pages={pages} onPage={onPage} />
        </div>
      )}
      <div className="mt-2">{children}</div>
    </section>
  );
}

function DatasetRow({ card, tokens }: { card: Card; tokens: string[] }) {
  useLanguage();
  const dept = card.department_display ?? card.department ?? "";
  const deptName = dept.trim() ? humanizeRaw(dept) : null;
  const description =
    (card.tables ?? []).map((t) => t.description?.trim()).find(Boolean) ??
    card.description?.trim() ??
    "";
  const updated = formatUpdatedAt(card.updated_at);
  return (
    <li
      className="result-card"
      style={{ border: "0.5px solid var(--border)", borderRadius: 8, padding: "13px 14px", background: "var(--bg)" }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
        {deptName ? (
          <span style={{ display: "inline-flex", alignItems: "center", gap: "0.35rem", color: "var(--text-muted)", fontSize: "0.8125rem" }}>
            <DeptIcon />
            {deptName}
          </span>
        ) : (
          <span />
        )}
        <span style={{ marginLeft: "auto", fontSize: "0.75rem", fontWeight: 600, letterSpacing: "0.04em", textTransform: "uppercase", color: "var(--text-muted)", whiteSpace: "nowrap" }}>
          {t("typeDataset")}
        </span>
      </div>
      <div className="mt-1" style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        <span aria-hidden="true" style={{ display: "inline-flex", color: "var(--blue-700)" }}>
          <DatabaseIcon />
        </span>
        <Link
          to={`/datasets/${encodeURIComponent(card.dataset)}`}
          className="stretched-link"
          style={{ color: "var(--blue-700)", fontSize: "0.9375rem", fontWeight: 500, overflowWrap: "anywhere" }}
        >
          <Highlight text={humanizeRaw(card.name)} tokens={tokens} />
        </Link>
      </div>
      {description ? (
        <p className="clamp-2 mt-1" style={{ color: "var(--text)", fontSize: "0.9375rem" }}>
          {description}
        </p>
      ) : null}
      <div className="mt-2 flex flex-wrap gap-2">
        <CatBadge value={card.classification} />
        <span className="badge badge-neutral">
          {t(card.table_count === 1 ? "tableCountOne" : "tableCountOther", { count: card.table_count })}
        </span>
        {updated && <span className="badge badge-neutral">{updated}</span>}
      </div>
    </li>
  );
}

function classificationBadgeClass(level: string): string {
  switch (level) {
    case "Public":
      return "badge-public";
    case "Internal":
      return "badge-department";
    case "Restricted":
      return "badge-restricted";
    default:
      return "badge-confidential";
  }
}

function classificationLabel(level: "Public" | "Internal" | "Restricted" | "Sensitive"): string {
  switch (level) {
    case "Public":
      return t("classificationPublic");
    case "Internal":
      return t("classificationInternal");
    case "Restricted":
      return t("classificationRestricted");
    case "Sensitive":
      return t("classificationSensitive");
  }
}

function TableResultCard({
  hit, datasetDisplay, deptDisplay, multiDept, tokens,
}: {
  hit: TableHit;
  datasetDisplay: string;
  deptDisplay: string | null;
  multiDept: boolean;
  tokens: string[];
}) {
  useLanguage();
  // Column count and personal-data counts are hidden until the search API
  // exposes them (TableHit has no column data); never invented here.
  // Classification renders only when the API provides data_classification.
  const level = normalizeClassification(hit.data_classification);
  const chips: React.ReactNode[] = [];
  if (level) {
    chips.push(
      <span key="classification" className={`badge ${classificationBadgeClass(level)}`}>
        {catLabel(hit.data_classification) ?? classificationLabel(level)}
      </span>,
    );
  }
  return (
    <ClickableLi
      url={tableUrl(hit.dataset, hit.name)}
      itemStyle={{
        border: "0.5px solid var(--border)",
        borderRadius: 8,
        borderLeft: "3px solid var(--blue-700)",
        padding: "12px 14px",
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
        <div className="min-w-0 flex-1">
          <Crumbs
            trail={
              multiDept && deptDisplay
                ? [{ label: humanizeRaw(deptDisplay) }, { label: datasetDisplay }]
                : [{ label: datasetDisplay }]
            }
          />
        </div>
        <span style={{ marginLeft: "auto", fontSize: "0.75rem", fontWeight: 600, letterSpacing: "0.04em", textTransform: "uppercase", color: "var(--text-muted)", whiteSpace: "nowrap" }}>
          {t("typeTable")}
        </span>
      </div>
      <div className="mt-1" style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
        <span aria-hidden="true" style={{ display: "inline-flex", color: "var(--blue-700)" }}>
          <TableIcon />
        </span>
        <span style={{ color: "var(--blue-700)", fontSize: "0.9375rem", fontWeight: 500, overflowWrap: "anywhere" }}>
          <Highlight text={humanizeRaw(hit.name)} tokens={tokens} />
        </span>
      </div>
      {hit.description ? (
        <p className="clamp-2 mt-1" style={{ color: "var(--text)", fontSize: "0.9375rem" }}>
          {hit.description}
        </p>
      ) : null}
      {chips.length > 0 && <div className="mt-2 flex flex-wrap gap-2">{chips}</div>}
      {(hit.matched_in?.length || hit.matched_columns?.length) ? (
        <p className="mt-1" style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
          {t("matchedIn")}: {(hit.matched_in ?? []).join(", ")}
          {(hit.matched_columns ?? []).length > 0 && (
            <>
              {" ("}
              {(hit.matched_columns ?? []).map((col, i) => (
                <span key={`${col}-${i}`}>
                  {i > 0 && ", "}
                  <Highlight text={col} tokens={tokens} />
                </span>
              ))}
              {")"}
            </>
          )}
        </p>
      ) : null}
    </ClickableLi>
  );
}

function ColumnResultCard({
  col, datasetDisplay, deptDisplay, multiDept, tokens,
}: {
  col: ColumnHit;
  datasetDisplay: string;
  deptDisplay: string | null;
  multiDept: boolean;
  tokens: string[];
}) {
  const tableDisplay = col.table ? humanizeRaw(col.table) : "";
  const datasetShort = truncateLeft(datasetDisplay);
  const fullPath = multiDept && deptDisplay
    ? `${humanizeRaw(deptDisplay)} › ${datasetDisplay} › ${tableDisplay}`
    : `${datasetDisplay} › ${tableDisplay}`;
  const tableTo = tableUrl(col.dataset, col.table);
  return (
    <li
      style={{
        background: "var(--bg-alt)",
        border: "0.5px solid var(--border)",
        borderRadius: 8,
        padding: "11px 12px",
        minWidth: 0,
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: "0.4rem", minWidth: 0, color: "var(--text)", fontFamily: MONO_FONT, fontSize: "0.9375rem", fontWeight: 600, overflowWrap: "anywhere" }}>
          <span aria-hidden="true" style={{ display: "inline-flex", color: "var(--text-muted)" }}>
            <ColumnsIcon />
          </span>
          <Highlight text={col.name ?? ""} tokens={tokens} />
        </span>
        {col.dataType && (
          <span className="badge badge-neutral" style={{ marginLeft: "auto", whiteSpace: "nowrap" }}>
            {col.dataType}
          </span>
        )}
      </div>
      <div className="mt-1">
        <Crumbs
          fullPath={fullPath}
          trail={[
            ...(multiDept && deptDisplay ? [{ label: humanizeRaw(deptDisplay) }] : []),
            { label: datasetShort, title: datasetDisplay },
            ...(tableTo && tableDisplay
              ? [{ label: tableDisplay, to: tableTo, title: tableDisplay }]
              : tableDisplay
                ? [{ label: tableDisplay }]
                : []),
          ]}
        />
      </div>
    </li>
  );
}
