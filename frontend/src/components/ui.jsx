import { cloneElement, createContext, useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";

export const ROLE = {
  admin: { label: "Administrador geral", short: "Admin" },
  lider: { label: "Contador-líder", short: "Líder" },
  contador: { label: "Contador", short: "Contador" },
  diretor: { label: "Diretor financeiro", short: "Diretor" },
};

// Paleta fixa dos grupos (migração 0049). A cor vem do cadastro do grupo; o índice só cobre grupos sem cor.
export const GROUP_COLORS = ["Vinho", "Azul", "Verde", "Âmbar", "Roxo", "Petróleo", "Terracota", "Grafite"];
export const groupColor = (group, index = 0) => group?.color || (index % GROUP_COLORS.length) + 1;

export function initials(name = "") {
  const words = name.split("·")[0].trim().split(/\s+/).filter(Boolean);
  return ((words[0]?.[0] ?? "") + (words.length > 1 ? words.at(-1)[0] : "")).toUpperCase() || "?";
}

export function displayName(name = "") {
  return name.split("·")[0].trim();
}

export const number = new Intl.NumberFormat("pt-BR");
export const money = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });
const dateFormat = new Intl.DateTimeFormat("pt-BR", { dateStyle: "medium" });
const dateTimeFormat = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });
const relative = new Intl.RelativeTimeFormat("pt-BR", { numeric: "auto" });

export function formatDate(value) {
  if (!value) return "—";
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(value + "T12:00:00") : new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : dateFormat.format(date);
}

export function formatDateTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : dateTimeFormat.format(date);
}

export function timeAgo(value) {
  const seconds = (new Date(value).getTime() - Date.now()) / 1000;
  const units = [["year", 31557600], ["month", 2629800], ["week", 604800], ["day", 86400], ["hour", 3600], ["minute", 60]];
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit);
  }
  return "agora";
}

export function formatCnpj(value = "") {
  return value.length === 14 ? value.replace(/^(.{2})(.{3})(.{3})(.{4})(.{2})$/, "$1.$2.$3/$4-$5") : value;
}

export function Button({ variant = "secondary", size, block, loading, icon: Icon, children, className = "", ...props }) {
  const classes = ["btn", variant, size, block && "block", className].filter(Boolean).join(" ");
  return (
    <button className={classes} aria-busy={loading || undefined} disabled={loading || props.disabled} {...props}>
      {loading ? <span className="spinner" aria-hidden="true" /> : Icon && <Icon size={18} strokeWidth={1.9} aria-hidden="true" />}
      {children}
    </button>
  );
}

export function IconButton({ label, icon: Icon, className = "", children, ...props }) {
  return (
    <button type="button" className={"icon-btn " + className} aria-label={label} title={label} {...props}>
      <Icon size={20} strokeWidth={1.75} aria-hidden="true" />
      {children}
    </button>
  );
}

export function Badge({ tone = "neutral", plain, children }) {
  return <span className={`badge ${tone}${plain ? " plain" : ""}`}>{children}</span>;
}

export function RoleBadge({ role }) {
  return <Badge tone={role}>{ROLE[role]?.short ?? role}</Badge>;
}

export function Card({ title, description, action, children, className = "", flush, as: Tag = "section", ...props }) {
  return (
    <Tag className={`card${flush ? " flush" : ""} ${className}`} {...props}>
      {(title || action) && (
        <header className="card-head">
          <div>
            {title && <h2>{title}</h2>}
            {description && <p>{description}</p>}
          </div>
          {action}
        </header>
      )}
      {children}
    </Tag>
  );
}

export function Field({ label, hint, error, children, className = "" }) {
  const id = useId();
  const child = typeof children === "function" ? children(id) : children;
  return (
    <label className={"field " + className} htmlFor={id}>
      <span>{label}</span>
      {typeof children === "function" ? child : <FieldControl id={id}>{child}</FieldControl>}
      {error ? <small className="error" role="alert">{error}</small> : hint ? <small>{hint}</small> : null}
    </label>
  );
}

function FieldControl({ id, children }) {
  return cloneElement(children, { id });
}

export function Empty({ title, children, action }) {
  return (
    <div className="empty">
      <div className="empty-art" aria-hidden="true"><i /><i /><i /></div>
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function Skeleton({ height = 16, width = "100%", style }) {
  return <div className="skeleton" style={{ height, width, ...style }} aria-hidden="true" />;
}

export function LoadingCard({ lines = 3 }) {
  return (
    <div className="card stack" aria-busy="true" aria-label="Carregando">
      <Skeleton height={20} width="40%" />
      {Array.from({ length: lines }, (_, index) => <Skeleton key={index} height={14} width={`${90 - index * 12}%`} />)}
    </div>
  );
}

export function Callout({ tone = "info", children }) {
  const Icon = { info: Info, warning: AlertTriangle, danger: XCircle, success: CheckCircle2 }[tone];
  return (
    <div className={`callout ${tone}`} role={tone === "danger" ? "alert" : "status"}>
      <Icon size={18} aria-hidden="true" />
      <div>{children}</div>
    </div>
  );
}

export function Metric({ icon: Icon, tone, label, value, hint, onClick }) {
  const Tag = onClick ? "button" : "div";
  return (
    <Tag className="metric" onClick={onClick} type={onClick ? "button" : undefined}>
      <div className="metric-top">
        <span className="metric-label">{label}</span>
        {Icon && <span className={`metric-icon ${tone ?? ""}`}><Icon size={18} aria-hidden="true" /></span>}
      </div>
      <span className="metric-value">{value}</span>
      {hint && <span className="subtle" style={{ fontSize: 13 }}>{hint}</span>}
    </Tag>
  );
}

export function Bars({ items, format = (value) => number.format(value), label }) {
  const max = Math.max(1, ...items.map((item) => item.value));
  return (
    <ul className="bars" aria-label={label}>
      {items.map((item) => (
        <li key={item.label} title={`${item.label}: ${format(item.value)}`}>
          <span>{item.label}</span>
          <strong>{format(item.value)}</strong>
          <span className="track" aria-hidden="true">
            <span className="fill" style={{ width: `${(item.value / max) * 100}%` }} />
          </span>
        </li>
      ))}
    </ul>
  );
}

/* Modal / gaveta com foco preso, Esc para fechar e retorno do foco. "full" ocupa quase a tela toda (detalhe de chamado). */
export function Dialog({ title, onClose, children, footer, drawer, wide, full }) {
  const panel = useRef(null);
  const headingId = useId();
  // onClose costuma ser uma função nova a cada render; guardada em ref para o efeito abaixo rodar só ao abrir
  // (antes ele reiniciava a cada atualização da tela e devolvia o foco e a rolagem ao topo).
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const previous = document.activeElement;
    const focusables = () => panel.current?.querySelectorAll(
      'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ) ?? [];
    (panel.current?.querySelector("[autofocus]") ?? focusables()[1] ?? focusables()[0])?.focus();
    const onKey = (event) => {
      if (event.key === "Escape") { event.stopPropagation(); close.current(); }
      if (event.key === "Tab") {
        const items = [...focusables()];
        if (!items.length) return;
        const first = items[0];
        const last = items.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKey);
      document.body.style.overflow = overflow;
      previous?.focus?.();
    };
  }, []);

  // Renderizado no .app (fora da página): um ancestral com transform (animação .enter) prendia o modal dentro do cartão.
  // No .app e não no body, para herdar o tema do perfil (ex.: .app.role-admin).
  return createPortal(
    <div className={`dialog-backdrop${drawer ? " drawer-backdrop" : ""}`} onMouseDown={(event) => event.target === event.currentTarget && onClose()}>
      <div ref={panel} className={`dialog${drawer ? " drawer" : ""}${wide ? " wide" : ""}${full ? " full" : ""}`} role="dialog" aria-modal="true" aria-labelledby={headingId}>
        <div className="dialog-head">
          <h2 id={headingId}>{title}</h2>
          <IconButton label="Fechar" icon={X} onClick={onClose} />
        </div>
        <div className="dialog-body">{children}</div>
        {footer && <div className="dialog-foot">{footer}</div>}
      </div>
    </div>,
    document.querySelector(".app") ?? document.body,
  );
}

/* Toasts */
const ToastContext = createContext(() => {});

export function ToastProvider({ children }) {
  const [toasts, setToasts] = useState([]);
  const push = useCallback((message, tone = "success") => {
    const id = Math.random().toString(36).slice(2);
    setToasts((current) => [...current.slice(-2), { id, message, tone }]);
    setTimeout(() => setToasts((current) => current.filter((toast) => toast.id !== id)), 5000);
  }, []);
  return (
    <ToastContext.Provider value={push}>
      {children}
      <div className="toasts" aria-live="polite">
        {toasts.map((toast) => {
          const Icon = { success: CheckCircle2, error: XCircle, info: Info }[toast.tone];
          return (
            <div key={toast.id} className={`toast ${toast.tone}`} role={toast.tone === "error" ? "alert" : "status"}>
              <Icon size={18} aria-hidden="true" />
              <span>{toast.message}</span>
            </div>
          );
        })}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  return useContext(ToastContext);
}

/* Carregamento simples de dados com recarga. */
export function useLoad(loader, deps = []) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const [version, setVersion] = useState(0);
  useEffect(() => {
    let active = true;
    setState((current) => ({ ...current, loading: true, error: null }));
    loader().then(
      (data) => active && setState({ data, error: null, loading: false }),
      (error) => active && setState({ data: null, error, loading: false }),
    );
    return () => { active = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, version]);
  return { ...state, reload: () => setVersion((value) => value + 1) };
}
