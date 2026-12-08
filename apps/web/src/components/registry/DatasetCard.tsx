import { useState } from "react";
import { Link } from "react-router-dom";
import type { DatasetCard as Card, RegistryTable } from "../../api/registry";
import { requestAccess, tableDisplayName } from "../../api/registry";
import { formatUpdatedAt, humanizeRaw, orNotProvided } from "../../utils/format";
import { useAuth } from "../../contexts/AuthContext";
import { t, useLanguage } from "../../i18n";
import { AccessBadge } from "./AccessBadge";
import { CatBadge } from "./CatBadge";

export function DatasetCard({ card, hideEmptyFields = false }: { card: Card; hideEmptyFields?: boolean }) {
  useLanguage();
  const dept = card.department_display ?? card.department ?? null;
  const description = (card.tables ?? []).map((t) => t.description?.trim()).find(Boolean)
    ?? card.description?.trim()
    ?? "";
  const updatedLabel = formatUpdatedAt(card.updated_at);

  return (
    <article
      className="flex flex-col p-5"
      style={{ border: "1px solid var(--border)", borderRadius: 6, background: "var(--bg)" }}
    >
      <div className="flex items-start justify-between gap-2">
        <h3
          className="min-w-0 flex-1 text-base font-medium"
          style={{ fontSize: "1.125rem", overflowWrap: "anywhere" }}
        >
          <Link
            to={`/datasets/${encodeURIComponent(card.dataset)}`}
            style={{ color: "var(--blue-700)" }}
          >
            {humanizeRaw(card.name)}
          </Link>
        </h3>
      </div>
      <p className="mt-1 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
        {humanizeRaw(dept)}
      </p>
      {description ? (
        <p className="clamp-2 mt-2 text-sm" style={{ color: "var(--text)", fontSize: "0.9375rem" }}>
          {description}
        </p>
      ) : hideEmptyFields ? null : (
        <p className="not-provided mt-2 text-sm" style={{ fontSize: "0.9375rem" }}>
          {t("noDescription")}
        </p>
      )}
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <CatBadge value={card.classification} />
        <span className="text-sm" style={{ color: "var(--text-muted)", fontSize: "0.8125rem" }}>
          {t(card.table_count === 1 ? "tableCountOne" : "tableCountOther", { count: card.table_count })}
        </span>
      </div>
      <div className="mt-2 flex-1" />
      {hideEmptyFields ? (
        updatedLabel ? (
          <p className="mt-2 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.8125rem" }}>
            {t("lastUpdated")} {updatedLabel}
          </p>
        ) : null
      ) : (
        <p className="mt-2 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.8125rem" }}>
          {t("lastUpdated")}{" "}
          <span className="not-provided">{orNotProvided(undefined)}</span>
        </p>
      )}
      <Link
        to={`/datasets/${encodeURIComponent(card.dataset)}`}
        className="btn-secondary mt-3 w-fit"
        style={{ padding: "0.4rem 1rem", fontSize: "0.875rem" }}
      >
        {t("viewDataset")}
      </Link>
    </article>
  );
}

export function RestrictedTeaser({ table }: { table: RegistryTable }) {
  useLanguage();
  const { isAuthenticated } = useAuth();
  const [state, setState] = useState<"idle" | "sending" | "sent" | "error">("idle");

  const onRequest = async () => {
    setState("sending");
    try {
      await requestAccess(table.fullyQualifiedName);
      setState("sent");
    } catch {
      setState("error");
    }
  };

  const dept = table.department_display ?? table.department ?? t("notProvided");

  return (
    <article
      className="flex flex-col p-5"
      style={{ border: "1px solid var(--border)", borderRadius: 6, background: "var(--bg)" }}
    >
      <div className="flex items-start justify-between gap-2">
        <h3 className="text-base font-medium" style={{ fontSize: "1.125rem", color: "var(--navy-900)" }}>
          {tableDisplayName(table) || t("notProvided")}
        </h3>
        <AccessBadge level={table.access_level ?? "restricted"} />
      </div>
      <p className="mt-1 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
        {dept}
      </p>
      <p className="mt-2 text-sm" style={{ color: "var(--text)", fontSize: "0.9375rem" }}>
        {t("accessRequiresAuth")}
      </p>
      <div className="mt-4 flex-1" />
      {state === "sent" ? (
        <p className="text-sm font-medium" role="status" style={{ color: "var(--public-fg)" }}>
          {t("accessRequested")}
        </p>
      ) : isAuthenticated ? (
        <button
          onClick={onRequest}
          disabled={state === "sending"}
          className="btn-primary w-fit"
          style={{ padding: "0.4rem 1rem", fontSize: "0.875rem" }}
        >
          {state === "sending" ? t("requesting") : t("requestAccess")}
        </button>
      ) : (
        <Link
          to="/login"
          className="btn-primary w-fit"
          style={{ padding: "0.4rem 1rem", fontSize: "0.875rem" }}
        >
          {t("signInToRequest")}
        </Link>
      )}
      {state === "error" && (
        <p className="mt-2 text-sm" role="alert" style={{ color: "var(--confid-fg)" }}>
          {t("requestFailed")}
        </p>
      )}
    </article>
  );
}
