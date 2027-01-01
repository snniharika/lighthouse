import { Search, SearchX } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Card, EmptyState, ErrorNotice, EventDetails, LoadingState, PageHeading, SelectField, SeverityBadge } from "../components/ui";
import { api, formatApiError } from "../lib/api";
import type { EventSearchResponse, SearchEvent } from "../types";

export function SearchPage() {
  const [query, setQuery] = useState("");
  const [severity, setSeverity] = useState("");
  const [results, setResults] = useState<EventSearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<SearchEvent | null>(null);

  async function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError("");
    setResults(null);
    try {
      setResults(await api.searchEvents(query, severity));
    } catch (err) {
      setError(formatApiError(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <>
      <PageHeading
        eyebrow="Event investigation"
        title="Search events"
        description="Search messages across events indexed by Lighthouse. Results are limited to your account."
      />
      <Card className="p-5 sm:p-7">
        <form onSubmit={search} className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_180px_auto] sm:items-end">
          <label className="block">
            <span className="mb-2 block text-sm font-medium text-main">Search message</span>
            <div className="relative">
              <Search size={17} className="field-icon" />
              <input
                className="field-control field-control-icon"
                placeholder="Try a phrase like failed_login"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
          </label>
          <SelectField label="Severity" value={severity} onChange={(e) => setSeverity(e.target.value)}>
            <option value="">All severities</option>
            {["LOW", "MEDIUM", "HIGH", "CRITICAL"].map((value) => <option key={value}>{value}</option>)}
          </SelectField>
          <button type="submit" disabled={loading} className="btn-primary px-5">
            <Search size={16} /> Search
          </button>
        </form>
      </Card>
      {error && <div className="mt-5"><ErrorNotice message={error} /></div>}
      <Card className="mt-5 overflow-hidden">
        <div className="border-b border-line px-5 py-4 sm:px-6">
          <h2 className="section-title">Results</h2>
          {results && <p className="mt-1 text-sm text-muted">{results.count} indexed event{results.count === 1 ? "" : "s"} returned</p>}
        </div>
        {loading ? (
          <LoadingState label="Searching indexed events..." />
        ) : results && results.results.length === 0 ? (
          <EmptyState
            title="No matching indexed events"
            description="Try a different phrase or severity. Newly submitted events may take a little time to be indexed."
            icon={<SearchX size={20} />}
          />
        ) : results ? (
          <div className="table-scroll">
            <table className="data-table data-table-events">
              <thead><tr><th>Source</th><th>Severity</th><th>Message</th><th>Timestamp</th><th /></tr></thead>
              <tbody>
                {results.results.map((event, index) => (
                  <tr key={`${event.id ?? "result"}-${event.timestamp}-${index}`}>
                    <td className="whitespace-nowrap font-medium text-main">{event.source}</td>
                    <td><SeverityBadge severity={event.severity} /></td>
                    <td className="max-w-[420px] text-muted">{event.message}</td>
                    <td className="whitespace-nowrap text-muted">{new Date(event.timestamp).toLocaleString()}</td>
                    <td>
                      <button
                        type="button"
                        className="rounded-lg px-2.5 py-1.5 text-xs font-semibold text-muted hover:bg-subtle hover:text-main"
                        onClick={() => setSelected(event)}
                      >
                        Details
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="border-t border-line px-5 py-3 text-xs text-muted sm:px-6">
              Search response provides indexed event fields; an event ID is not included in this API response.
            </p>
          </div>
        ) : (
          <EmptyState
            title="Search your event history"
            description="Enter a search phrase or choose a severity to find indexed event records."
            icon={<Search size={20} />}
          />
        )}
      </Card>
      {selected && <EventDetails event={selected} onClose={() => setSelected(null)} />}
    </>
  );
}
