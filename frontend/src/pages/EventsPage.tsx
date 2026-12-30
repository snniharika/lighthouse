import { Activity, ArrowLeft, ArrowRight, Eye, Plus, Send } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Button, Card, EmptyState, ErrorNotice, EventDetails, FormField, LoadingState, PageHeading, SelectField, SeverityBadge, Toast } from "../components/ui";
import { useRealtime } from "../contexts/RealtimeContext";
import { api, formatApiError } from "../lib/api";
import type { EventRecord, Severity } from "../types";

const PAGE_SIZE = 20;

export function EventsPage() {
  const [events, setEvents] = useState<EventRecord[]>([]);
  const [severity, setSeverity] = useState("");
  const [sourceFilter, setSourceFilter] = useState("");
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<EventRecord | null>(null);
  const [source, setSource] = useState("");
  const [eventSeverity, setEventSeverity] = useState<Severity>("MEDIUM");
  const [message, setMessage] = useState("");
  const [sending, setSending] = useState(false);
  const [feedback, setFeedback] = useState("");
  const { latestEvent } = useRealtime();

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const rows = await api.events({
        severity: severity ? (severity as Severity) : undefined,
        source: sourceFilter.trim() || undefined,
        skip: page * PAGE_SIZE,
        limit: PAGE_SIZE,
      });
      setEvents(rows);
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setLoading(false);
    }
  }, [page, severity, sourceFilter]);

  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    if (latestEvent) void load();
  }, [latestEvent?.id, load]);

  async function ingest(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFeedback("");
    setError("");
    setSending(true);
    try {
      await api.ingestEvent({ source: source.trim(), severity: eventSeverity, message: message.trim() });
      setFeedback("Event accepted and queued for processing.");
      setSource("");
      setEventSeverity("MEDIUM");
      setMessage("");
      setPage(0);
      await load();
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setSending(false);
    }
  }

  function updateFilter(setter: (value: string) => void, value: string) {
    setter(value);
    setPage(0);
  }

  return (
    <>
      <PageHeading
        eyebrow="Event management"
        title="Events"
        description="Explore the signals submitted to your workspace or ingest a new event."
      />
      {error && <div className="mb-5"><ErrorNotice message={error} onRetry={() => void load()} /></div>}
      {feedback && (
        <Toast message={feedback} onDismiss={() => setFeedback("")} />
      )}
      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">
        <Card className="min-w-0 overflow-hidden">
          <div className="flex flex-wrap items-end justify-between gap-4 border-b border-line p-5 sm:p-6">
            <div>
              <h2 className="section-title">Event stream</h2>
              <p className="mt-1 text-sm text-muted">Newest records appear first</p>
            </div>
            <div className="flex flex-wrap gap-3">
              <SelectField
                label="Severity"
                aria-label="Filter events by severity"
                value={severity}
                onChange={(e) => updateFilter(setSeverity, e.target.value)}
                className="w-[145px]"
              >
                <option value="">All severities</option>
                {["LOW", "MEDIUM", "HIGH", "CRITICAL"].map((value) => <option key={value}>{value}</option>)}
              </SelectField>
              <FormField
                label="Source"
                aria-label="Filter by exact source"
                placeholder="All sources"
                value={sourceFilter}
                onChange={(e) => updateFilter(setSourceFilter, e.target.value)}
                className="w-[180px]"
              />
            </div>
          </div>
          {loading ? (
            <LoadingState label="Loading events..." />
          ) : error ? null : events.length === 0 ? (
            <EmptyState
              title="No matching events"
              description={page > 0 ? "There are no more records on this page." : "Submit your first event or adjust the filters to see activity."}
              icon={<Activity size={20} />}
            />
          ) : (
            <>
              <div className="table-scroll">
                <table className="data-table data-table-events">
                  <thead>
                    <tr><th>Event</th><th>Source</th><th>Severity</th><th>Message</th><th>Timestamp</th><th /></tr>
                  </thead>
                  <tbody>
                    {events.map((event) => (
                      <tr key={event.id}>
                        <td className="whitespace-nowrap font-mono text-xs text-muted">#{event.id}</td>
                        <td className="whitespace-nowrap font-medium text-main">{event.source}</td>
                        <td><SeverityBadge severity={event.severity} /></td>
                        <td className="max-w-[280px] truncate font-mono text-xs text-muted" title={event.message}>{event.message}</td>
                        <td className="whitespace-nowrap text-muted">{new Date(event.timestamp).toLocaleString()}</td>
                        <td>
                          <button
                            type="button"
                            className="rounded-lg p-2 text-muted hover:bg-subtle hover:text-main"
                            aria-label={`View event ${event.id}`}
                            onClick={() => setSelected(event)}
                          >
                            <Eye size={16} />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <div className="flex items-center justify-between border-t border-line px-5 py-4">
                <span className="text-xs text-muted">Page {page + 1} · {events.length} records</span>
                <div className="flex gap-2">
                  <button
                    className="pagination-button"
                    disabled={page === 0}
                    onClick={() => setPage((current) => Math.max(0, current - 1))}
                    aria-label="Previous page"
                  >
                    <ArrowLeft size={15} />
                  </button>
                  <button
                    className="pagination-button"
                    disabled={events.length < PAGE_SIZE}
                    onClick={() => setPage((current) => current + 1)}
                    aria-label="Next page"
                  >
                    <ArrowRight size={15} />
                  </button>
                </div>
              </div>
            </>
          )}
        </Card>

        <Card className="p-5 sm:p-6">
          <div className="mb-5 flex items-start gap-3">
            <div className="metric-icon metric-card-sage"><Plus size={18} /></div>
            <div>
              <h2 className="section-title">Ingest an event</h2>
              <p className="mt-1 text-sm leading-5 text-muted">Add a security signal to the processing pipeline.</p>
            </div>
          </div>
          <form className="space-y-4" onSubmit={ingest}>
            <FormField
              label="Source"
              name="event-source"
              placeholder="e.g. auth-service"
              maxLength={100}
              value={source}
              onChange={(e) => setSource(e.target.value)}
              required
            />
            <SelectField label="Severity" name="event-severity" value={eventSeverity} onChange={(e) => setEventSeverity(e.target.value as Severity)}>
              {["LOW", "MEDIUM", "HIGH", "CRITICAL"].map((value) => <option key={value}>{value}</option>)}
            </SelectField>
            <label className="block">
              <span className="mb-2 block text-sm font-medium text-main">Message</span>
              <textarea
                name="event-message"
                className="field-control min-h-[120px] resize-y"
                placeholder="Describe the event"
                maxLength={1000}
                value={message}
                onChange={(e) => setMessage(e.target.value)}
                required
              />
              <span className="mt-1.5 block text-xs text-muted">Up to 1,000 characters</span>
            </label>
            <Button type="submit" className="w-full" disabled={sending}>
              <Send size={15} /> {sending ? "Submitting..." : "Submit event"}
            </Button>
          </form>
          <p className="mt-4 text-xs leading-5 text-muted">
            Submitted events are accepted for asynchronous processing. Detection and alert delivery are handled by the backend.
          </p>
        </Card>
      </div>
      {selected && <EventDetails event={selected} onClose={() => setSelected(null)} />}
    </>
  );
}
