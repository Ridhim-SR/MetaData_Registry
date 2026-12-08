import { DepartmentGrid } from "../components/registry/DepartmentGrid";
import { t, useLanguage } from "../i18n";

export function DepartmentsPage() {
  useLanguage();
  return (
    <div style={{ background: "var(--bg)" }}>
      <div className="page-container mx-auto w-full max-w-7xl px-4 pt-8 sm:px-6 lg:px-8">
        <h1 className="font-bold" style={{ color: "var(--navy-900)", fontSize: "clamp(2rem, 4vw, 2.5rem)", lineHeight: 1.2 }}>
          {t("deptDirTitle")}
        </h1>
        <p className="mt-1 text-sm" style={{ color: "var(--text-muted)", fontSize: "0.9375rem" }}>
          {t("deptDirSubtitle")}
        </p>
      </div>
      <DepartmentGrid />
    </div>
  );
}
