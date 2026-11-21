// L.E.O. Pill — minimal state-driven HUD content.
//
// States mirror the existing LEO backend enum (standby/listening/thinking/speaking)
// but are driven here by a self-contained timer, because this PoC is isolated from
// the Python backend. In a real migration this would poll /get_telemetry or listen
// to a Tauri event instead.

import { useEffect, useState } from "react";

type State = "standby" | "listening" | "thinking" | "speaking";

const STATES: State[] = ["standby", "listening", "thinking", "speaking"];

const COLOR: Record<State, string> = {
  standby: "#7d879e",
  listening: "#58a7e8",
  thinking: "#e0a44e",
  speaking: "#efc26a",
};

const LABEL: Record<State, string> = {
  standby: "STANDBY",
  listening: "LISTENING",
  thinking: "THINKING",
  speaking: "SPEAKING",
};

export default function App() {
  const [state, setState] = useState<State>("standby");

  useEffect(() => {
    let i = 0;
    const id = window.setInterval(() => {
      i = (i + 1) % STATES.length;
      setState(STATES[i]);
    }, 3000);
    return () => window.clearInterval(id);
  }, []);

  const active = state !== "standby";
  const color = COLOR[state];

  return (
    <div className="pill" data-state={state}>
      <span className="edge-light" />
      <span className="accent" style={{ background: color, boxShadow: `0 0 10px ${color}` }} />
      <Waveform color={color} active={active} state={state} />
      <span className="state-text" style={{ color }}>{LABEL[state]}</span>
    </div>
  );
}

function Waveform({ color, active, state }: { color: string; active: boolean; state: State }) {
  const bars = 6;
  return (
    <div className="wave" aria-hidden="true">
      {Array.from({ length: bars }).map((_, i) => (
        <i
          key={i}
          style={{
            background: color,
            animationDelay: `${i * 0.12}s`,
            animationName: `wave-${state}`,
            animationDuration: state === "speaking" ? "0.9s" : state === "listening" ? "1.1s" : "1.7s",
            animationIterationCount: active ? "infinite" : "1",
            animationPlayState: active ? "running" : "paused",
            height: active ? undefined : "4px",
            opacity: active ? 0.9 : 0.3,
          }}
        />
      ))}
    </div>
  );
}
