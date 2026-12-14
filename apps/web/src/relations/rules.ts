/**
 * Department-relations rules: the ONLY file to edit when the way departments
 * are related should change. No rule names a specific department, so a newly
 * onboarded department is related automatically from its metadata.
 *
 * Five kinds of connection:
 *   1. scheme       – both departments work on the same scheme/programme
 *   2. beneficiary  – both serve or deal with the same group of people
 *   3. joinable_id  – both have a column holding the same identifier
 *                     (Aadhaar, PAN, bank account...), so records can be matched
 *   4. sensitive    – both hold the same kind of sensitive data (from tags)
 *   5. geography    – the finest map level a department reports at; used as a
 *                     FILTER, not as lines (almost everyone has district data)
 */

export type ConnectionType = "scheme" | "beneficiary" | "joinable_id" | "sensitive";

/** Which metadata a rule is tested against. */
export type RuleScope =
  | "text" // dataset name + description, table names, column names/descriptions
  | "column" // column names, display names and descriptions only
  | "tag"; // classification tags on datasets, tables and columns

export interface ConnectorRule {
  id: string;
  label: string;
  type: ConnectionType;
  /** How much one shared connector adds to a department link's strength. */
  weight: number;
  scope: RuleScope;
  pattern: RegExp;
  /**
   * Glossary terms that mean exactly this. A column tagged with one is a
   * CONFIRMED match; pattern matches are only suggestions.
   */
  glossaryTerms?: string[];
}

export interface GeographyLevel {
  id: "district" | "block" | "village" | "coordinates";
  label: string;
  /** Finer levels have a higher rank. */
  rank: number;
  pattern: RegExp;
}

/**
 * `links`: whether sharing this type relates two departments. Only specific
 * evidence does: the same scheme, or the same ID column. Beneficiary words
 * (women, workers, SC/ST…) and sensitivity tags (PII, financial) appear in
 * almost every department, so they would relate everyone to everyone.
 */
export const CONNECTION_TYPES: Record<
  ConnectionType,
  { label: string; short: string; color: string; help: string; links: boolean }
> = {
  scheme: {
    label: "Same scheme",
    short: "Scheme",
    color: "#7c3aed",
    help: "Both departments work on the same government scheme or programme.",
    links: true,
  },
  beneficiary: {
    label: "Same beneficiaries",
    short: "Beneficiaries",
    color: "#ea580c",
    help: "Both serve or deal with the same group of people.",
    links: false,
  },
  joinable_id: {
    label: "Joinable ID column",
    short: "Joinable ID",
    color: "#0d9488",
    help: "Both have a column holding the same identifier, so their records can be matched.",
    links: true,
  },
  sensitive: {
    label: "Same sensitive data",
    short: "Sensitive data",
    color: "#dc2626",
    help: "Both hold the same kind of sensitive data, per their classification tags.",
    links: false,
  },
};

export const CONNECTORS: ConnectorRule[] = [
  // 1. Schemes / programmes run or reported on by several departments.
  { id: "mgnrega", label: "MGNREGA", type: "scheme", weight: 4, scope: "text", pattern: /mgnrega|\bnrega\b|mahatma gandhi national rural/i },
  { id: "pmay", label: "PM Awas Yojana", type: "scheme", weight: 4, scope: "text", pattern: /\bpmay|awas yojana|awaas/i },
  { id: "pmkisan", label: "PM-KISAN", type: "scheme", weight: 4, scope: "text", pattern: /pm[- _]?kisan/i },
  { id: "pmksy", label: "PM Krishi Sinchai Yojana", type: "scheme", weight: 4, scope: "text", pattern: /pmksy|krishi sinchai|per drop more crop/i },
  { id: "nrlm", label: "NRLM / Self-help groups", type: "scheme", weight: 4, scope: "text", pattern: /\bnrlm\b|aajeevika|ajeevika|self[- ]help group|\bshgs?\b/i },

  // 2. The same groups of people.
  { id: "farmers", label: "Farmers", type: "beneficiary", weight: 2, scope: "text", pattern: /farmer|kisan|krishak/i },
  { id: "women", label: "Women & girls", type: "beneficiary", weight: 2, scope: "text", pattern: /\bwomen|\bgirls?\b|mother|matru|kanya|female/i },
  { id: "dbt", label: "DBT beneficiaries", type: "beneficiary", weight: 2, scope: "text", pattern: /\bdbt|direct benefit/i },
  { id: "workers", label: "Workers & labourers", type: "beneficiary", weight: 2, scope: "text", pattern: /labou?rers?|\bworkers?\b|shramik|job[ _]?card/i },
  // Works contractors only: "firm" alone also means licensed nurseries/dealers.
  { id: "contractors", label: "Works contractors", type: "beneficiary", weight: 2, scope: "text", pattern: /contractor|tender|\bbids?\b|firm_?pan/i },
  { id: "sc_st", label: "SC / ST & minorities", type: "beneficiary", weight: 1, scope: "text", pattern: /\bsc\b|\bst\b|caste|scheduled (caste|tribe)|minorit/i },
  { id: "constituency", label: "MLAs & constituencies", type: "beneficiary", weight: 2, scope: "text", pattern: /constituen|vidhan_?sabha|lok_?sabha|\bmla\b/i },

  // 3. Identifier columns. Column scope only: a description saying "Aadhaar"
  //    is not a column you can match records on.
  {
    id: "aadhaar", label: "Aadhaar number", type: "joinable_id", weight: 3, scope: "column",
    pattern: /aa?dhaa?r|\buid(ai)?\b|uid_|_uid\b/i, glossaryTerms: ["UIDAI_Aadhaar"],
  },
  {
    id: "bank_account", label: "Bank account number", type: "joinable_id", weight: 3, scope: "column",
    pattern: /bank_?(ac|acc|account)|account_?(no|num|number)|acc_?no/i, glossaryTerms: ["Bank_Account"],
  },
  {
    // A branch code, not an account: only ever matches another IFSC column.
    id: "ifsc", label: "IFSC code", type: "joinable_id", weight: 1, scope: "column",
    pattern: /ifsc/i, glossaryTerms: ["IFSC"],
  },
  {
    id: "pan", label: "PAN", type: "joinable_id", weight: 3, scope: "column",
    pattern: /(^|[^a-z])pan(_?(no|number|card)|[^a-z]|$)|firm_?pan|pannumber/i, glossaryTerms: ["PAN"],
  },
  {
    id: "mobile", label: "Mobile number", type: "joinable_id", weight: 2, scope: "column",
    // "mobile_no", "applicant_mobile", "MobileNo" — not "Mobile Team".
    pattern: /(^|[^a-z])(mobile|phone)(?![\s_-]*team)([^a-z]|$)|mobile_?(no|num|number)|phone_?(no|num|number)|contact_?(no|number)/i,
    glossaryTerms: ["Mobile_Number"],
  },
  {
    id: "ration_card", label: "Ration card", type: "joinable_id", weight: 3, scope: "column",
    // "ration" as its own word only: it is inside registration, duration, operation...
    pattern: /ration_?card|rashan|(^|[^a-z])ration([^a-z]|$)/i, glossaryTerms: ["Ration_Card"],
  },
  {
    id: "job_card", label: "MGNREGA job card", type: "joinable_id", weight: 3, scope: "column",
    pattern: /job_?card/i, glossaryTerms: ["Job_Card"],
  },
  {
    id: "farmer_id", label: "Farmer registration ID", type: "joinable_id", weight: 3, scope: "column",
    pattern: /farmer_?(id|code|reg)|kisan_?(id|code)/i, glossaryTerms: ["Farmer_ID"],
  },

  // 4. Sensitive data, from classification tags (e.g. MDSF.PII, FieldTag.Financial).
  { id: "pii", label: "Personal data (PII)", type: "sensitive", weight: 1, scope: "tag", pattern: /pii|personal/i },
  { id: "financial", label: "Financial data", type: "sensitive", weight: 1, scope: "tag", pattern: /financial|banking/i },
  { id: "restricted", label: "Sensitive / biometric", type: "sensitive", weight: 1, scope: "tag", pattern: /sensitive|biometric|confidential/i },
];

/** 5. Geography levels, coarse to fine; used to filter departments. */
export const GEOGRAPHY_LEVELS: GeographyLevel[] = [
  { id: "district", label: "District", rank: 1, pattern: /district|dist_?code|\bdistt?\b/i },
  { id: "block", label: "Block", rank: 2, pattern: /\bblocks?\b|block_/i },
  { id: "village", label: "Village / Gram Panchayat", rank: 3, pattern: /village|gram[ _]?panchayat|\bgp_|panchayat_/i },
  { id: "coordinates", label: "Exact location (lat/long)", rank: 4, pattern: /latitude|longitude|\blat\b|\blongs?\b|geospatial/i },
];

/** Link strength thresholds (sum of shared connector weights). */
export const STRENGTH = { strong: 6, medium: 3 } as const;
