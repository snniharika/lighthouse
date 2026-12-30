import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Bell,
  CheckCircle2,
  Clock3,
  ShieldAlert,
  ShieldCheck,
  Search,
  Sparkles,
  Shield,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Link } from "react-router-dom";
import { useCallback, useEffect, useState } from "react";
import type { ReactNode } from "react";
import { Card, EmptyState, ErrorNotice, LoadingState, SeverityBadge } from "../components/ui";
import { useRealtime } from "../contexts/RealtimeContext";
import { api, formatApiError } from "../lib/api";
import type { AlertRecord, AlertStats, EventRecord, Severity } from "../types";

const severities: Severity[] = ["LOW", "MEDIUM", "HIGH", "CRITICAL"];

export function DashboardPage() {
  const [events, setEvents] = useState<EventRecord[]>([]);
  const [alerts, setAlerts] = useState<AlertRecord[]>([]);
  const [stats, setStats] = useState<AlertStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const { latestEvent, latestAlert } = useRealtime();

  const load = useCallback(async () => {
    setError("");
    try {
      const [eventRows, alertRows, alertStats] = await Promise.all([
        api.events({ limit: 100 }),
        api.alerts(),
        api.alertStats(),
      ]);
      setEvents(eventRows);
      setAlerts(alertRows);
      setStats(alertStats);
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (latestEvent || latestAlert) void load();
  }, [latestEvent?.id, latestAlert?.id, load]);

  const distribution = severities.map((severity) => ({
    severity: severity.charAt(0) + severity.slice(1).toLowerCase(),
    count: events.filter((event) => event.severity === severity).length,
    key: severity,
  }));

  return (
    <>
      <section className="dashboard-hero mb-6">
        <div>
          <p className="eyebrow">Security overview</p>
          <h1>Good to have you here.</h1>
          <p>A clear view of the activity, alerts and signals in your workspace.</p>
        </div>
        <Link to="/events" className="btn-primary relative z-10">
          <Activity size={16} /> Explore events <ArrowRight size={15} />
        </Link>
        <div className="dashboard-hero-mark" aria-hidden="true">
          <Shield size={104} strokeWidth={0.8} />
        </div>
      </section>
      {error && <div className="mb-5"><ErrorNotice message={error} onRetry={() => void load()} /></div>}
      {loading ? (
        <LoadingState label="Gathering your workspace activity..." />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard
              label="Events fetched"
              value={events.length}
              helper="Latest 100 event records"
              icon={<Activity size={18} />}
              tone="sage"
            />
            <MetricCard
              label="Total alerts"
              value={stats?.total_alerts ?? 0}
              helper="Alerts in your workspace"
              icon={<Bell size={18} />}
              tone="blue"
            />
            <MetricCard
              label="Unresolved"
              value={stats?.unresolved_alerts ?? 0}
              helper="Awaiting your attention"
              icon={<ShieldAlert size={18} />}
              tone="lavender"
            />
            <MetricCard
              label="High + critical"
              value={(stats?.high_severity_alerts ?? 0) + (stats?.critical_severity_alerts ?? 0)}
              helper={`${stats?.high_severity_alerts ?? 0} high · ${stats?.critical_severity_alerts ?? 0} critical`}
              icon={<AlertTriangle size={18} />}
              tone="sand"
            />
          </div>

          <div className="mt-5 grid gap-5 xl:grid-cols-[1.4fr_1fr]">
            <Card className="p-5 sm:p-6">
              <div className="mb-5 flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="section-title">Event severity</h2>
                  <p className="mt-1 text-sm text-muted">Distribution across the latest {events.length} events fetched</p>
                </div>
                <span className="flex items-center gap-1.5 rounded-full border border-line bg-subtle px-3 py-1.5 text-xs font-medium text-muted">
                  <Sparkles size={13} /> Live data
                </span>
              </div>
              {events.length === 0 ? (
                <EmptyState
                  title="No events yet"
                  description="Once you submit events, their severity distribution will appear here."
                  icon={<Activity size={20} />}
                />
              ) : (
                <div className="h-[230px] w-full">
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={distribution} margin={{ top: 8, right: 8, bottom: 0, left: -18 }}>
                      <CartesianGrid stroke="var(--chart-grid)" vertical={false} />
                      <XAxis dataKey="severity" axisLine={false} tickLine={false} tick={{ fill: "var(--chart-label)", fontSize: 12 }} />
                      <YAxis allowDecimals={false} axisLine={false} tickLine={false} tick={{ fill: "var(--chart-label)", fontSize: 12 }} />
                      <Tooltip
                        cursor={{ fill: "var(--chart-hover)" }}
                        contentStyle={{ background: "var(--panel)", border: "1px solid var(--line)", borderRadius: 12, color: "var(--main)" }}
                      />
                      <Bar dataKey="count" name="Events" radius={[6, 6, 0, 0]} fill="#91a99a" />
                    </BarChart>
                  </ResponsiveContainer>
                </div>
              )}
            </Card>
            <Card className="p-5 sm:p-6">
              <div className="mb-4 flex items-start justify-between gap-3">
                <div>
                  <h2 className="section-title">Recent alerts</h2>
                  <p className="mt-1 text-sm text-muted">Your latest security signals</p>
                </div>
                <Link to="/alerts" className="text-sm font-semibold text-muted hover:text-main">View all</Link>
              </div>
              {alerts.length === 0 ? (
                <EmptyState
                  title="All quiet for now"
                  description="When a detection rule creates an alert, it will show up here."
                  icon={<ShieldCheck size={20} />}
                />
              ) : (
                <div className="divide-y divide-line">
                  {alerts.slice(0, 5).map((alert) => (
                    <div key={alert.id} className="flex items-start gap-3 py-3.5 first:pt-1 last:pb-1">
                      <div className={`metric-icon ${alert.resolved ? "metric-card-sage" : "severity-high"}`}>
                        {alert.resolved ? <CheckCircle2 size={16} /> : <Bell size={16} />}
                      </div>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <p className="text-sm font-semibold text-main">{alert.alert_type.replaceAll("_", " ")}</p>
                          <SeverityBadge severity={alert.severity} />
                        </div>
                        <p className="mt-1 truncate text-xs text-muted">{alert.description}</p>
                        <p className="mt-1.5 flex items-center gap-1 text-xs text-muted">
                          <Clock3 size={12} /> {new Date(alert.created_at).toLocaleString()}
                        </p>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </Card>
          </div>

          <Card className="mt-5 p-5 sm:p-6">
            <div className="mb-4 flex items-start justify-between gap-4">
              <div>
                <h2 className="section-title">Recent events</h2>
                <p className="mt-1 text-sm text-muted">Latest signals from your event stream</p>
              </div>
              <Link to="/events" className="text-sm font-semibold text-muted hover:text-main">Browse events</Link>
            </div>
            {events.length === 0 ? (
              <EmptyState
                title="No event activity"
                description="Ingest your first event to start monitoring activity across your workspace."
                icon={<Activity size={20} />}
              />
            ) : (
              <div className="table-scroll">
                <table className="data-table data-table-compact">
                  <thead><tr><th>Source</th><th>Severity</th><th>Message</th><th>Received</th></tr></thead>
                  <tbody>
                    {events.slice(0, 6).map((event) => (
                      <tr key={event.id}>
                        <td className="font-medium text-main">{event.source}</td>
                        <td><SeverityBadge severity={event.severity} /></td>
                        <td className="max-w-[360px] truncate font-mono text-xs text-muted">{event.message}</td>
                        <td className="whitespace-nowrap text-muted">{new Date(event.timestamp).toLocaleString()}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>

          <div className="mt-5 grid gap-4 sm:grid-cols-2">
            <QuickLink
              to="/events"
              title="Submit an event"
              text="Send a signal into your secure event pipeline."
              icon={<Activity size={17} />}
            />
            <QuickLink
              to="/search"
              title="Search indexed events"
              text="Find details across events available in search."
              icon={<Search size={17} />}
            />
          </div>
        </>
      )}
    </>
  );
}

function MetricCard({
  label,
  value,
  helper,
  icon,
  tone,
}: {
  label: string;
  value: number;
  helper: string;
  icon: ReactNode;
  tone: "sage" | "blue" | "lavender" | "sand";
}) {
  return (
    <Card className={`metric-card metric-card-${tone} p-5`}>
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="metric-label">{label}</p>
          <p className="metric-value mt-4">{value.toLocaleString()}</p>
          <p className="mt-1.5 text-xs text-muted">{helper}</p>
        </div>
        <div className={`metric-icon metric-card-${tone}`}>{icon}</div>
      </div>
    </Card>
  );
}

function QuickLink({ to, title, text, icon }: { to: string; title: string; text: string; icon: ReactNode }) {
  return (
    <Link to={to} className="surface-card flex items-center gap-4 p-4 transition hover:-translate-y-0.5 hover:shadow-soft">
      <div className="metric-icon metric-card-sage">{icon}</div>
      <div className="min-w-0 flex-1">
        <p className="text-sm font-semibold text-main">{title}</p>
        <p className="mt-1 text-xs leading-5 text-muted">{text}</p>
      </div>
      <ArrowRight size={16} className="text-muted" />
    </Link>
  );
}
