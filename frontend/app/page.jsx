"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { backendUrl } from "../lib/config";

/**
 * @typedef {{role: "user"|"assistant", content: string, toolCalls?: ToolEvent[]}} Message
 * @typedef {{tool: string, args: Object, ok?: boolean, result?: any, status: "running"|"done"|"error"}} ToolEvent
 * @typedef {{items: CartItem[], subtotal_inr: number, total_inr: number, restaurant?: any}} Cart
 * @typedef {{dish_dataset_id: string, name: string, qty: number, price_inr: number}} CartItem
 */

const DEMO_LOGINS = [
  { label: "Demo: veg + peanut allergy (Bengaluru)", index: 0 },
  { label: "Demo: Jain (Mumbai)", index: 1 },
  { label: "Demo: non-veg + shellfish allergy (Delhi)", index: 2 },
];

export default function ChatPage() {
  const [token, setToken] = useState(null);
  const [username, setUsername] = useState("");
  /** @type {[Message[], any]} */
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  /** @type {[Cart|null, any]} */
  const [cart, setCart] = useState(null);
  const [loginBusy, setLoginBusy] = useState(false);
  /** login/network errors surface here — never fail silently */
  const [error, setError] = useState("");
  const bottomRef = useRef(null);

  const refreshCart = useCallback(async (tok) => {
    try {
      const res = await fetch(backendUrl("/api/cart"), {
        headers: { Authorization: `Bearer ${tok}` },
      });
      if (res.ok) setCart(await res.json());
    } catch {
      /* backend offline */
    }
  }, []);

  useEffect(() => {
    const saved =
      typeof window !== "undefined" ? localStorage.getItem("tg_token") : null;
    if (saved) {
      setToken(saved);
      refreshCart(saved);
    }
  }, [refreshCart]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, streaming]);

  async function demoLogin(index) {
    setError("");
    setLoginBusy(true);
    try {
      const res = await fetch(backendUrl("/api/auth/demo"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index }),
      });
      if (!res.ok) {
        throw new Error(
          `login failed (HTTP ${res.status}) — the backend may still be ` +
          `waking up on Render; retry in ~30s`,
        );
      }
      const body = await res.json();
      if (!body.access_token) throw new Error("no token in response");
      setToken(body.access_token);
      setUsername(body.username);
      localStorage.setItem("tg_token", body.access_token);
      refreshCart(body.access_token);
    } catch (e) {
      setError(
        `Could not reach the backend at ${backendUrl("")} — ` +
        `${String(e.message || e)}`,
      );
    } finally {
      setLoginBusy(false);
    }
  }

  function logout() {
    localStorage.removeItem("tg_token");
    setToken(null);
    setMessages([]);
    setCart(null);
  }

  async function send() {
    if (!input.trim() || !token || streaming) return;
    const text = input.trim();
    setInput("");
    setMessages((m) => [...m, { role: "user", content: text }]);
    setStreaming(true);

    const history = [...messages, { role: "user", content: text }]
      .slice(-12)
      .map((m) => ({ role: m.role, content: m.content }));

    let assistantContent = "";
    const toolEvents = [];
    setMessages((m) => [...m, { role: "assistant", content: "", toolCalls: [] }]);

    try {
      const res = await fetch(backendUrl("/api/chat"), {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${token}`,
          Accept: "text/event-stream",
        },
        body: JSON.stringify({ message: text, history }),
      });
      if (!res.ok || !res.body) throw new Error(`chat failed: ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n\n");
        buffer = lines.pop() || "";
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          const payload = line.slice(6).trim();
          if (payload === "[DONE]") continue;
          let ev;
          try {
            ev = JSON.parse(payload);
          } catch {
            continue;
          }
          if (ev.type === "tool_call") {
            toolEvents.push({
              tool: ev.tool,
              args: ev.args || {},
              status: "running",
            });
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = {
                ...copy[copy.length - 1],
                toolCalls: [...toolEvents],
              };
              return copy;
            });
          } else if (ev.type === "tool_result") {
            const last = toolEvents.find(
              (t) => t.tool === ev.tool && t.status === "running"
            );
            if (last) {
              last.ok = Boolean(ev.ok);
              last.result = ev.result;
              last.status = ev.ok ? "done" : "error";
              setMessages((m) => {
                const copy = [...m];
                copy[copy.length - 1] = {
                  ...copy[copy.length - 1],
                  toolCalls: [...toolEvents],
                };
                return copy;
              });
            }
            if (
              ["add_to_cart", "place_order", "cancel_order"].includes(ev.tool)
            ) {
              refreshCart(token);
            }
          } else if (ev.type === "message") {
            assistantContent += ev.content;
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = {
                ...copy[copy.length - 1],
                content: assistantContent,
              };
              return copy;
            });
          } else if (ev.type === "error") {
            assistantContent += `\n⚠️ ${ev.detail}`;
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = {
                ...copy[copy.length - 1],
                content: assistantContent,
              };
              return copy;
            });
          }
        }
      }
    } catch (e) {
      setMessages((m) => {
        const copy = [...m];
        copy[copy.length - 1] = {
          ...copy[copy.length - 1],
          content: `⚠️ connection error: ${String(e)}`,
        };
        return copy;
      });
    } finally {
      setStreaming(false);
      refreshCart(token);
    }
  }

  if (!token) {
    return (
      <div className="login-wrap">
        <div className="login-card">
          <h1>Twiggy Genie 🧞</h1>
          <p>AI food-ordering agent — safe, guardrailed, MCP-powered.</p>
          {error && (
            <p className="error-banner" role="alert">
              {error}
            </p>
          )}
          <div className="login-buttons">
            {DEMO_LOGINS.map((d) => (
              <button
                key={d.index}
                onClick={() => demoLogin(d.index)}
                disabled={loginBusy}
              >
                {loginBusy ? "Waking up server / logging in…" : d.label}
              </button>
            ))}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <header>
        <span>
          Twiggy Genie 🧞 {username && <em>({username})</em>}
        </span>
        <button className="ghost" onClick={logout}>
          Log out
        </button>
      </header>
      <div className="main">
        <div className="chat">
          {messages.length === 0 && (
            <div className="empty">
              Try:{" "}
              <b>
                &quot;order something spicy under ₹300 that arrives in 30
                minutes, no peanuts, I&apos;m vegetarian&quot;
              </b>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`bubble ${m.role}`}>
              {m.role === "user" ? (
                m.content
              ) : (
                <>
                  {m.content}
                  {m.toolCalls && m.toolCalls.length > 0 && (
                    <div className="toolcards">
                      {m.toolCalls.map((t, j) => (
                        <ToolCard key={j} event={t} />
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          ))}
          {streaming && (
            <div className="bubble assistant typing">genie is thinking…</div>
          )}
          <div ref={bottomRef} />
        </div>
        <aside className="cart-panel">
          <h3>Live cart</h3>
          {cart && cart.items && cart.items.length > 0 ? (
            <>
              {cart.restaurant && (
                <p className="cart-resto">{cart.restaurant.name}</p>
              )}
              <ul>
                {cart.items.map((it) => (
                  <li key={it.dish_dataset_id}>
                    <span>
                      {it.name} ×{it.qty}
                    </span>
                    <span>₹{it.price_inr.toFixed(0)}</span>
                  </li>
                ))}
              </ul>
              <p className="cart-total">Total ₹{cart.total_inr.toFixed(0)}</p>
            </>
          ) : (
            <p className="empty-cart">empty — ask the genie to add something</p>
          )}
          <p className="hint">
            All guardrails run server-side: diet, allergens (fail-closed),
            closed restaurants, budget, single-use confirmations.
          </p>
        </aside>
      </div>
      <footer>
        <textarea
          rows={2}
          placeholder="Tell the genie what you want…"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
        />
        <button onClick={send} disabled={streaming || !input.trim()}>
          {streaming ? "…" : "Send"}
        </button>
      </footer>
    </div>
  );
}

function ToolCard({ event }) {
  const [open, setOpen] = useState(false);
  const color =
    event.status === "error"
      ? "#c0392b"
      : event.status === "running"
      ? "#7f8c8d"
      : "#27ae60";
  return (
    <div className="toolcard" style={{ borderColor: color }}>
      <button className="toolcard-head" onClick={() => setOpen(!open)}>
        <span className="dot" style={{ background: color }} />
        <code>{event.tool}</code>
        <span className="chev">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="toolcard-body">
          <pre>{JSON.stringify(event.args, null, 1)}</pre>
          {event.result !== undefined && (
            <pre className="result">
              {JSON.stringify(event.result, null, 1)?.slice(0, 1200)}
            </pre>
          )}
        </div>
      )}
    </div>
  );
}
