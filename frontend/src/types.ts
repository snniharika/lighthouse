export type Severity = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export interface EventRecord {
  id: number;
  source: string;
  severity: Severity;
  message: string;
  timestamp: string;
  user_id: number;
}

export type SearchEvent = Omit<EventRecord, "id"> & { id?: number };

export interface AlertRecord {
  id: number;
  alert_type: "BRUTE_FORCE" | "API_ABUSE" | "SUSPICIOUS_AUTH";
  severity: Severity;
  source_identifier: string | null;
  description: string;
  created_at: string;
  resolved: boolean;
}

export interface AlertStats {
  total_alerts: number;
  resolved_alerts: number;
  unresolved_alerts: number;
  high_severity_alerts: number;
  critical_severity_alerts: number;
}

export interface AlertFilters {
  alert_type?: AlertRecord["alert_type"] | "";
  severity?: Severity | "";
  status?: "OPEN" | "RESOLVED" | "";
  start_date?: string;
  end_date?: string;
}

export interface EventSearchResponse {
  count: number;
  results: SearchEvent[];
}

export interface EventFilters {
  severity?: Severity;
  source?: string;
  skip?: number;
  limit?: number;
}

export interface EventInput {
  source: string;
  severity: Severity;
  message: string;
}
