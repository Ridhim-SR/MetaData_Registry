import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { listDatasets } from "../../api/registry";
import { useAuth } from "../../contexts/AuthContext";
import { t, useLanguage } from "../../i18n";
import { hasValidUpdatedAt } from "../../utils/format";
import { DatasetCard } from "./DatasetCard";
import { EmptyBlock, ErrorBlock, Skeleton } from "./StateBlocks";

/**
 * "Recently updated datasets" — the same visible catalog the Explore page
 * lists (restricted datasets appear with their access badge, never their
 * schema), newest first, so guests and signed-in viewers see the home page
 * and the catalog agree. No large dashed boxes.
 */
export function PublicDataSection() {
  useLanguage();
  const { isAuthenticated } = useAuth();
  const catalog = useQuery({
    queryKey: ["registry-catalog-recent", isAuthenticated],
    queryFn: () => listDatasets(),
    retry: false,
  });

  // Dated datasets first (newest first), undated ones after in catalog order.
  const shown = [...(catalog.data?.items ?? [])]
    .sort((a, b) => (hasValidUpdatedAt(b.updated_at) ? b.updated_at : 0) - (hasValidUpdatedAt(a.updated_at) ? a.updated_at : 0))
    .slice(0, 6);
  // Loader on every fetch so stale cards never flash as current.
  const isPending = catalog.isPending || catalog.isFetching;
  const error = catalog.error;
  // Without any valid dates there is nothing "recent" to show.
  const hasAnyDates = shown.some((card) => hasValidUpdatedAt(card.updated_at));
  const heading = hasAnyDates ? t("recentlyUpdated") : t("latestDatasets");

  return (
    <section
      aria-label={heading}
      style={{ background: "var(--bg)", borderTop: "1px solid var(--border)" }}
    >
      <div className="page-container mx-auto w-full max-w-7xl px-4 py-10 sm:px-6 lg:px-8">
        <div>
          <div
            className="gap-3"
            style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}
          >
            <h2 className="font-medium" style={{ color: "var(--navy-900)", fontSize: "1.5rem", lineHeight: 1.3 }}>
              {heading}
            </h2>
            <Link
              to="/explore"
              className="font-semibold"
              style={{ color: "var(--blue-700)", fontSize: "1rem", whiteSpace: "nowrap" }}
            >
              {t("browseAll")}
            </Link>
          </div>
          <p className="mt-1 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
            {t("latestSubtitle")}
          </p>
        </div>

        {isPending && (
          <div
            className="mt-4"
            style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "16px" }}
            role="status"
            aria-label={t("datasetsLoading")}
          >
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-44" />
            ))}
          </div>
        )}

        {!isPending && error && (
          <div className="mt-4">
            <ErrorBlock
              message={t("datasetsUnavailable")}
              onRetry={() => catalog.refetch()}
            />
          </div>
        )}

        {!isPending && !error && shown.length === 0 && (
          <div className="mt-2">
            <EmptyBlock
              title={t("noDatasets")}
              body={t("noDatasetsHint")}
              action={
                <Link to="/explore" className="btn-secondary" style={{ fontSize: "0.875rem" }}>
                  {t("browseCatalog")}
                </Link>
              }
            />
          </div>
        )}

        {!isPending && !error && shown.length > 0 && (
          <div
            className="mt-4"
            style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: "16px" }}
          >
            {shown.map((card) => (
              <DatasetCard key={card.dataset} card={card} hideEmptyFields />
            ))}
          </div>
        )}
      </div>
    </section>
  );
}
