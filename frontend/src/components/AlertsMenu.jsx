// Sino do topo: alertas da carteira (PNCP, avisos e solicitações) gerados pelo monitor.
import { useCallback, useEffect, useRef, useState } from "react";
import { Bell, CalendarClock, CheckCheck, FileSignature, Gavel, Inbox, Lightbulb, ListChecks, Megaphone, RefreshCw, Settings } from "lucide-react";
import { api } from "../api.js";
import { useRouter } from "../router.jsx";
import { timeAgo } from "./ui.jsx";
import { reviewPath } from "../pages/bidReviewPath.js";

const ICONS = { publications: Gavel, changes: RefreshCw, deadlines: CalendarClock, contracts: FileSignature, notices: Megaphone, requests: Inbox, suggestions: Lightbulb, routines: ListChecks };

export default function AlertsMenu({ notices = 0 }) {
  const { navigate } = useRouter();
  const [open, setOpen] = useState(false);
  const [data, setData] = useState({ unread: 0, items: [] });
  const [seen, setSeen] = useState(new Set());
  const root = useRef(null);

  const load = useCallback(() => api("/api/alertas").then(setData, () => {}), []);

  useEffect(() => {
    load();
    const timer = setInterval(load, 60000);
    return () => clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => event.key === "Escape" && setOpen(false);
    const onClick = (event) => root.current && !root.current.contains(event.target) && setOpen(false);
    document.addEventListener("keydown", onKey);
    document.addEventListener("mousedown", onClick);
    return () => { document.removeEventListener("keydown", onKey); document.removeEventListener("mousedown", onClick); };
  }, [open]);

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (next) {
      // Ao abrir, mostra os novos destacados e já marca tudo como lido.
      setSeen(new Set(data.items.filter((item) => !item.read).map((item) => item.id)));
      if (data.unread > 0) api("/api/alertas/lidos", { method: "POST" }).then(setData, () => {});
    }
  };

  const go = (link) => {
    setOpen(false);
    if (!link) return;
    // Licitação do PNCP abre a ficha de pontos de atenção; a ficha tem o link para o portal.
    const review = reviewPath(link);
    if (review) navigate(review);
    else if (link.startsWith("https://")) window.open(link, "_blank", "noopener,noreferrer");
    else navigate(link);
  };

  const total = data.unread + notices;
  const label = total ? `Alertas, ${total} novos` : "Alertas";

  return (
    <div className="alerts" ref={root}>
      <button type="button" className="icon-btn" aria-label={label} title="Alertas" aria-expanded={open} aria-haspopup="dialog" onClick={toggle}>
        <Bell size={20} strokeWidth={1.75} aria-hidden="true" />
        {total > 0 && <span className="dot" />}
      </button>
      {open && (
        <div className="alerts-panel" role="dialog" aria-label="Alertas da carteira">
          <header>
            <strong>Alertas</strong>
            <button type="button" className="btn ghost sm" onClick={() => go("/perfil")}><Settings size={16} aria-hidden="true" />Configurar</button>
          </header>
          {data.items.length === 0 ? (
            <p className="alerts-empty">
              Nenhum alerta ainda. Novas licitações, prazos e contratos dos clientes da sua carteira aparecem aqui.
            </p>
          ) : (
            <ul className="list alerts-list">
              {data.items.map((item) => {
                const Icon = ICONS[item.topic] ?? Bell;
                return (
                  <li key={item.id}>
                    <button type="button" className={`list-item${seen.has(item.id) ? " fresh" : ""}`} onClick={() => go(item.link)}>
                      <span className={`alert-icon ${item.topic}`} aria-hidden="true"><Icon size={16} strokeWidth={1.9} /></span>
                      <span className="grow">
                        <strong>{item.title}</strong>
                        {item.body && <span className="meta clamp">{item.body}</span>}
                        {reviewPath(item.link) && <span className="alerts-review"><ListChecks size={13} aria-hidden="true" />Ver pontos de atenção</span>}
                        <span className="meta">{timeAgo(item.created_at)}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          <footer>
            <button type="button" className="btn ghost sm" onClick={() => go("/avisos")}>
              <Megaphone size={16} aria-hidden="true" />Avisos da equipe{notices > 0 ? ` (${notices})` : ""}
            </button>
            {seen.size > 0 && <span className="subtle row" style={{ gap: 4, fontSize: 12 }}><CheckCheck size={14} aria-hidden="true" />Marcados como lidos</span>}
          </footer>
        </div>
      )}
    </div>
  );
}
