import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { api, websocketUrl } from "../lib/api";
import { useAuth } from "./AuthContext";
import type { AlertRecord, EventRecord } from "../types";

export type ConnectionState = "connecting" | "live" | "reconnecting" | "offline";
interface RealtimeValue {
  eventState: ConnectionState;
  alertState: ConnectionState;
  latestEvent: EventRecord | null;
  latestAlert: AlertRecord | null;
}

const RealtimeContext = createContext<RealtimeValue | null>(null);

function openStream<T>(
  path: string,
  onMessage: (value: T) => void,
  onState: (state: ConnectionState) => void,
  active: () => boolean,
) {
  let socket: WebSocket | null = null;
  let timer: number | undefined;
  let stopped = false;
  let attempts = 0;

  const connect = async () => {
    if (stopped || !active()) return;
    onState(attempts === 0 ? "connecting" : "reconnecting");
    try {
      const { ticket } = await api.createWebsocketTicket();
      if (stopped || !active()) return;
      const url = new URL(websocketUrl(path));
      url.searchParams.set("ticket", ticket);
      socket = new WebSocket(url);
      socket.onopen = () => {
        attempts = 0;
        onState("live");
      };
      socket.onmessage = (message) => {
        try {
          onMessage(JSON.parse(message.data) as T);
        } catch {
          // Ignore messages that do not match the stream's JSON contract.
        }
      };
      socket.onerror = () => socket?.close();
      socket.onclose = () => {
        if (stopped || !active()) return;
        attempts += 1;
        onState("reconnecting");
        const delay = Math.min(30_000, 800 * 2 ** Math.min(attempts - 1, 5));
        timer = window.setTimeout(connect, delay + Math.random() * 350);
      };
    } catch {
      if (stopped || !active()) return;
      attempts += 1;
      onState("reconnecting");
      const delay = Math.min(30_000, 800 * 2 ** Math.min(attempts - 1, 5));
      timer = window.setTimeout(connect, delay + Math.random() * 350);
    }
  };

  void connect();
  return () => {
    stopped = true;
    if (timer !== undefined) window.clearTimeout(timer);
    socket?.close();
  };
}

export function RealtimeProvider({ children }: { children: ReactNode }) {
  const { isAuthenticated } = useAuth();
  const [eventState, setEventState] = useState<ConnectionState>("offline");
  const [alertState, setAlertState] = useState<ConnectionState>("offline");
  const [latestEvent, setLatestEvent] = useState<EventRecord | null>(null);
  const [latestAlert, setLatestAlert] = useState<AlertRecord | null>(null);

  useEffect(() => {
    if (!isAuthenticated) {
      setEventState("offline");
      setAlertState("offline");
      setLatestEvent(null);
      setLatestAlert(null);
      return;
    }
    const active = () => isAuthenticated;
    const closeEvents = openStream<EventRecord>(
      "/ws/stream",
      setLatestEvent,
      setEventState,
      active,
    );
    const closeAlerts = openStream<AlertRecord>(
      "/ws/alerts",
      setLatestAlert,
      setAlertState,
      active,
    );
    return () => {
      closeEvents();
      closeAlerts();
    };
  }, [isAuthenticated]);

  const value = useMemo(
    () => ({ eventState, alertState, latestEvent, latestAlert }),
    [eventState, alertState, latestEvent, latestAlert],
  );
  return (
    <RealtimeContext.Provider value={value}>
      {children}
    </RealtimeContext.Provider>
  );
}

export function useRealtime() {
  const value = useContext(RealtimeContext);
  if (!value) throw new Error("useRealtime must be used inside RealtimeProvider");
  return value;
}
