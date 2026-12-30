import { CheckCircle2, X } from "lucide-react";
import { useEffect } from "react";
import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode, SelectHTMLAttributes } from "react";
import type { EventRecord, SearchEvent, Severity } from "../types";

export function Button({
  children,
  variant = "primary",
  className = "",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "quiet" | "danger";
}) {
  return (
    <button
      className={`btn-${variant} ${className}`}
      {...props}
    >
      {children}
    </button>
  );
}

export function Card({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`surface-card ${className}`}>
      {children}
    </section>
  );
}

export function PageHeading({
  eyebrow,
  title,
  description,
  action,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  action?: ReactNode;
}) {
  return (
    <div className="page-heading mb-7 flex flex-wrap items-end justify-between gap-4">
      <div>
        {eyebrow && <p className="eyebrow mb-2">{eyebrow}</p>}
        <h1>
          {title}
        </h1>
        {description && (
          <p className="max-w-2xl">
            {description}
          </p>
        )}
      </div>
      {action}
    </div>
  );
}

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span className={`severity-badge severity-${severity.toLowerCase()}`}>
      <span className="h-1.5 w-1.5 rounded-full bg-current" />
      {severity.toLowerCase()}
    </span>
  );
}

export function EmptyState({
  title,
  description,
  icon,
}: {
  title: string;
  description: string;
  icon: ReactNode;
}) {
  return (
    <div className="empty-state">
      <div className="empty-state-icon mb-3">
        {icon}
      </div>
      <h3 className="section-title">{title}</h3>
      <p className="section-subtitle mt-1 max-w-sm leading-6">{description}</p>
    </div>
  );
}

export function LoadingState({ label = "Loading..." }: { label?: string }) {
  return (
    <div className="px-5 py-7" role="status" aria-label={label}>
      <span className="sr-only">{label}</span>
      <div className="mb-5 flex items-center gap-2 text-xs font-medium text-muted">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-sage" />
        {label}
      </div>
      <div className="space-y-3" aria-hidden="true">
        <div className="skeleton h-3 w-1/3" />
        <div className="skeleton h-3 w-4/5" />
        <div className="skeleton h-3 w-1/2" />
      </div>
    </div>
  );
}

export function ErrorNotice({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="notice notice-error flex flex-wrap items-center justify-between gap-3"
    >
      <span>{message}</span>
      {onRetry && (
        <button onClick={onRetry} className="font-semibold underline underline-offset-2">
          Try again
        </button>
      )}
    </div>
  );
}

export function Toast({
  message,
  onDismiss,
}: {
  message: string;
  onDismiss: () => void;
}) {
  useEffect(() => {
    const timer = window.setTimeout(onDismiss, 4000);
    return () => window.clearTimeout(timer);
  }, [message, onDismiss]);

  return (
    <div className="toast" role="status" aria-live="polite">
      <span className="toast-icon"><CheckCircle2 size={17} /></span>
      <span className="min-w-0 flex-1">{message}</span>
      <button
        type="button"
        className="icon-button h-8 w-8 border-0 bg-transparent"
        aria-label="Dismiss notification"
        onClick={onDismiss}
      >
        <X size={15} />
      </button>
    </div>
  );
}

export function EventDetails({
  event,
  onClose,
}: {
  event: EventRecord | SearchEvent;
  onClose: () => void;
}) {
  return (
    <div
      className="modal-backdrop fixed inset-0 z-50 flex items-center justify-center p-4"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section
        aria-labelledby="event-detail-title"
        aria-modal="true"
        role="dialog"
        className="modal-panel w-full max-w-xl p-6 sm:p-7"
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <p className="eyebrow">Event detail</p>
            <h2 id="event-detail-title" className="mt-2 text-xl font-semibold text-main">
              Event {event.id ? `#${event.id}` : "search result"}
            </h2>
          </div>
          <button
            type="button"
            aria-label="Close event details"
            className="rounded-lg p-2 text-muted hover:bg-subtle"
            onClick={onClose}
          >
            <X size={18} />
          </button>
        </div>
        <div className="mt-6 grid gap-4 sm:grid-cols-2">
          <Detail label="Source" value={event.source} />
          <div>
            <span className="detail-label">Severity</span>
            <div className="mt-2">
              <SeverityBadge severity={event.severity} />
            </div>
          </div>
          <Detail
            label="Timestamp"
            value={new Date(event.timestamp).toLocaleString()}
          />
          {event.id && <Detail label="Event ID" value={String(event.id)} />}
          <div className="sm:col-span-2">
            <span className="detail-label">Message</span>
            <p className="detail-message mt-2 whitespace-pre-wrap break-words rounded-xl px-4 py-3 font-mono text-sm leading-6">
              {event.message}
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}

function Detail({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <span className="detail-label">{label}</span>
      <p className="mt-2 break-words text-sm font-medium text-main">{value}</p>
    </div>
  );
}

export function FormField({
  label,
  hint,
  className = "",
  ...props
}: InputHTMLAttributes<HTMLInputElement> & {
  label: string;
  hint?: string;
}) {
  const id = props.id || props.name;
  return (
    <label className={`block ${className}`} htmlFor={id}>
      <span className="field-label">{label}</span>
      <input id={id} className="field-control" {...props} />
      {hint && <span className="mt-1.5 block text-xs text-muted">{hint}</span>}
    </label>
  );
}

export function SelectField({
  label,
  children,
  className = "",
  ...props
}: SelectHTMLAttributes<HTMLSelectElement> & {
  label: string;
}) {
  const id = props.id || props.name;
  return (
    <label className={`block ${className}`} htmlFor={id}>
      <span className="field-label">{label}</span>
      <select id={id} className="field-control" {...props}>
        {children}
      </select>
    </label>
  );
}
