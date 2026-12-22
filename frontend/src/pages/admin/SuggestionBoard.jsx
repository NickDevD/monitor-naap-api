// Quadro das sugestões enviadas por contadores e líderes (Gestão > Sugestões).
// Colunas por status, cartões ordenados por prioridade e complexidade; arrastar muda o status.
import { useEffect, useMemo, useRef, useState } from "react";
import { Eye, Flag, Gauge, Lock, MessageSquare, Paperclip, Repeat, Search, Users } from "lucide-react";
import { api } from "../../api.js";
import {
  Attachments, COMPLEXITY, Conversation, FLOW, FREQUENCY, IMPACT, KindLabel, PRIORITY, REACH, STATUS, StatusBadge,
  SuggestionContent, SuggestionDialog, SuggestionFacts,
} from "../../components/suggestions.jsx";
import { Badge, Button, Card, Dialog, Empty, Field, LoadingCard, displayName, timeAgo, useLoad, useToast } from "../../components/ui.jsx";

const COLUMNS = [
  { key: "nova", title: "Novas", statuses: ["nova"] },
  { key: "em_analise", title: "Em análise", statuses: ["em_analise"] },
  { key: "planejada", title: "Planejadas", statuses: ["planejada"] },
  { key: "em_desenvolvimento", title: "Em desenvolvimento", statuses: ["em_desenvolvimento"] },
  { key: "encerrada", title: "Encerradas", statuses: ["entregue", "recusada"] },
];
const PRIORITY_RANK = { urgente: 0, alta: 1, media: 2, baixa: 3 };
const COMPLEXITY_RANK = { pequena: 0, media: 1, grande: 2 };
const COMPLEXITY_SHORT = { pequena: "P", media: "M", grande: "G" };

function order(a, b) {
  return (PRIORITY_RANK[a.priority] ?? 4) - (PRIORITY_RANK[b.priority] ?? 4)
    || (COMPLEXITY_RANK[a.complexity] ?? 3) - (COMPLEXITY_RANK[b.complexity] ?? 3)
    || new Date(a.created_at) - new Date(b.created_at);
}

function closedOrder(a, b) {
  return new Date(b.status_changed_at) - new Date(a.status_changed_at);
}

function BoardCard({ item, onOpen, onDragStart }) {
  return (
    <li>
      <button
        type="button"
        className={`sg-card${item.unread ? " unread" : ""}`}
        draggable
        onDragStart={(event) => { event.dataTransfer.setData("text/plain", item.id); event.dataTransfer.effectAllowed = "move"; onDragStart(item); }}
        onClick={() => onOpen(item.id)}
        aria-label={`#${item.number} ${item.title}${item.unread ? ", com novidade" : ""}`}
      >
        <span className="sg-card-top">
          <span className="sg-number">#{item.number}</span>
          <KindLabel kind={item.kind} />
          {item.unread && <i className="sg-dot" title="Novidade do autor" />}
        </span>
        <strong className="sg-card-title">{item.title}</strong>
        <span className="sg-card-author">{displayName(item.author)} · {item.group}</span>
        <span className="sg-card-tags">
          {item.priority ? <Badge tone={PRIORITY[item.priority].tone}>{PRIORITY[item.priority].label}</Badge> : <Badge tone="neutral" plain>Sem prioridade</Badge>}
          {item.complexity && <span className="sg-size" title={`Complexidade ${COMPLEXITY[item.complexity].toLowerCase()}`}>{COMPLEXITY_SHORT[item.complexity]}</span>}
          {item.status === "entregue" || item.status === "recusada" ? <StatusBadge status={item.status} /> : null}
        </span>
        <span className="sg-card-foot">
          <span title={`Impacto: ${IMPACT[item.impact]?.label}`}><Gauge size={13} aria-hidden="true" />{IMPACT[item.impact]?.label}</span>
          <span title={`Frequência: ${FREQUENCY[item.frequency]}`}><Repeat size={13} aria-hidden="true" />{FREQUENCY[item.frequency]}</span>
          {item.reach !== "so_eu" && <span title={`Quem usa: ${REACH[item.reach]}`}><Users size={13} aria-hidden="true" />{REACH[item.reach]}</span>}
          {item.comments > 0 && <span><MessageSquare size={13} aria-hidden="true" />{item.comments}</span>}
          {item.files > 0 && <span><Paperclip size={13} aria-hidden="true" />{item.files}</span>}
        </span>
      </button>
    </li>
  );
}

// Encerrar pede o desfecho (entregue ou não será feita) e um recado opcional ao autor.
function CloseDialog({ item, onClose, onConfirm }) {
  const [outcome, setOutcome] = useState("entregue");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  return (
    <Dialog
      title={`Encerrar #${item.number}`}
      onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="primary" loading={busy} onClick={async () => { setBusy(true); await onConfirm(outcome, message); }}>Encerrar</Button></>}
    >
      <div className="stack">
        <div className="segmented" role="radiogroup" aria-label="Desfecho">
          {["entregue", "recusada"].map((key) => (
            <button key={key} type="button" role="radio" aria-checked={outcome === key} aria-pressed={outcome === key} onClick={() => setOutcome(key)}>{STATUS[key].label}</button>
          ))}
        </div>
        <Field label="Recado ao autor" hint={outcome === "entregue" ? "Ex.: onde encontrar a novidade e como usar." : "Explique o motivo; ajuda a pessoa a sugerir de outro jeito."}>
          <textarea className="textarea" rows={4} maxLength={2000} value={message} onChange={(event) => setMessage(event.target.value)} />
        </Field>
      </div>
    </Dialog>
  );
}

function Detail({ id, onClose, onChanged }) {
  const toast = useToast();
  const data = useLoad(() => api(`/api/gestao/sugestoes/${id}`), [id]);
  const [item, setItem] = useState(null);
  const [status, setStatus] = useState("");
  const [message, setMessage] = useState("");
  const [note, setNote] = useState("");
  const savedNote = useRef("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!data.data) return;
    setItem(data.data);
    setStatus(data.data.status);
    setNote(data.data.admin_note);
    savedNote.current = data.data.admin_note;
    onChanged();
  }, [data.data]); // eslint-disable-line react-hooks/exhaustive-deps

  const patch = async (body, done) => {
    setBusy(true);
    try {
      const updated = await api(`/api/gestao/sugestoes/${id}`, { method: "PATCH", body });
      setItem(updated);
      setStatus(updated.status);
      onChanged();
      if (done) toast(done);
      return true;
    } catch (error) {
      toast(error.message, "error");
      return false;
    } finally {
      setBusy(false);
    }
  };

  const saveStatus = async () => {
    if (await patch({ status, message }, "Status atualizado. O autor foi avisado no sino.")) setMessage("");
  };

  const saveNote = async () => {
    const previous = savedNote.current;
    if (note === previous) return;
    savedNote.current = note;
    if (!await patch({ admin_note: note }, "Anotação salva.")) savedNote.current = previous;
  };

  // Esc e clique fora fecham sem tirar o foco do campo: a anotação em edição é salva antes de sair.
  const close = () => {
    if (item) saveNote();
    onClose();
  };

  const comment = async (text) => {
    setItem(await api(`/api/gestao/sugestoes/${id}/comentarios`, { method: "POST", body: { message: text } }));
    onChanged();
  };

  return (
    <SuggestionDialog
      item={item}
      error={data.error}
      onClose={close}
      side={item && (
        <>
          <section className="sg-panel sg-triage">
            <Field label="Status">
              <select className="select" value={status} onChange={(event) => setStatus(event.target.value)}>
                {[...FLOW, "recusada"].map((key) => <option key={key} value={key}>{STATUS[key].label}</option>)}
              </select>
            </Field>
            {status !== item.status && (
              <div className="stack sg-status-change">
                <Field label="Recado ao autor" hint="Opcional. Vai junto do aviso no sino.">
                  <textarea className="textarea" rows={3} maxLength={2000} value={message} onChange={(event) => setMessage(event.target.value)} />
                </Field>
                <div className="row" style={{ justifyContent: "flex-end" }}>
                  <Button size="sm" onClick={() => { setStatus(item.status); setMessage(""); }}>Desfazer</Button>
                  <Button size="sm" variant="primary" loading={busy} onClick={saveStatus}>Mudar para {STATUS[status].label}</Button>
                </div>
              </div>
            )}
            <div className="field">
              <span>Prioridade</span>
              <div className="segmented" role="radiogroup" aria-label="Prioridade">
                {Object.entries(PRIORITY).map(([key, option]) => (
                  <button key={key} type="button" role="radio" aria-checked={item.priority === key} aria-pressed={item.priority === key} disabled={busy}
                    onClick={() => patch({ priority: item.priority === key ? null : key })}>{option.label}</button>
                ))}
              </div>
            </div>
            <div className="field">
              <span>Complexidade</span>
              <div className="segmented" role="radiogroup" aria-label="Complexidade">
                {Object.entries(COMPLEXITY).map(([key, label]) => (
                  <button key={key} type="button" role="radio" aria-checked={item.complexity === key} aria-pressed={item.complexity === key} disabled={busy}
                    onClick={() => patch({ complexity: item.complexity === key ? null : key })}>{label}</button>
                ))}
              </div>
            </div>
          </section>

          <SuggestionFacts item={item} showAuthor />

          <section className="sg-section sg-private">
            <h3><Lock size={14} aria-hidden="true" /> Anotação interna</h3>
            <textarea
              className="textarea" rows={4} maxLength={4000} value={note}
              placeholder="Só a Gestão vê: ideias de solução, telas afetadas, estimativa…"
              aria-label="Anotação interna"
              onChange={(event) => setNote(event.target.value)}
              onBlur={saveNote}
            />
          </section>
        </>
      )}
    >
      {item && (
        <>
          <SuggestionContent item={item} />

          {item.attachments.length > 0 && (
            <section className="sg-section">
              <h3>Anexos</h3>
              <Attachments items={item.attachments} base={`/api/gestao/sugestoes/${id}/arquivos`} />
            </section>
          )}

          <section className="sg-section">
            <h3>Andamento e conversa</h3>
            <Conversation events={item.events} viewer="gestao" onSend={comment} placeholder="Pergunte um detalhe ou dê retorno ao autor (ele recebe no sino)…" />
          </section>
        </>
      )}
    </SuggestionDialog>
  );
}

export default function SuggestionBoard() {
  const toast = useToast();
  const data = useLoad(() => api("/api/gestao/sugestoes"));
  const [items, setItems] = useState([]);
  const [query, setQuery] = useState("");
  const [priority, setPriority] = useState("");
  const [open, setOpen] = useState(null);
  const [dragging, setDragging] = useState(null);
  const [over, setOver] = useState(null);
  const [closing, setClosing] = useState(null);
  const [allClosed, setAllClosed] = useState(false);

  useEffect(() => { if (data.data) setItems(data.data); }, [data.data]);

  const visible = useMemo(() => {
    const text = query.trim().toLowerCase();
    return items.filter((item) => (!priority || (priority === "none" ? !item.priority : item.priority === priority))
      && (!text || `#${item.number} ${item.title} ${item.author} ${item.group} ${item.area}`.toLowerCase().includes(text)));
  }, [items, query, priority]);

  const columns = COLUMNS.map((column) => {
    let list = visible.filter((item) => column.statuses.includes(item.status));
    list = column.key === "encerrada" ? list.sort(closedOrder) : list.sort(order);
    const total = list.length;
    if (column.key === "encerrada" && !allClosed) list = list.slice(0, 12);
    return { ...column, list, total };
  });

  const stats = {
    unread: items.filter((item) => item.unread).length,
    untriaged: items.filter((item) => !item.priority && !["entregue", "recusada"].includes(item.status)).length,
    open: items.filter((item) => !["entregue", "recusada"].includes(item.status)).length,
  };

  const move = async (item, status, message = "") => {
    const previous = items;
    setItems((current) => current.map((entry) => (entry.id === item.id ? { ...entry, status, status_changed_at: new Date().toISOString() } : entry)));
    try {
      await api(`/api/gestao/sugestoes/${item.id}`, { method: "PATCH", body: { status, message } });
      toast(`#${item.number} agora está em ${STATUS[status].label}. O autor foi avisado.`);
      window.dispatchEvent(new Event("naap-sugestoes"));
    } catch (error) {
      setItems(previous);
      toast(error.message, "error");
    }
  };

  const drop = (column) => {
    setOver(null);
    const item = dragging;
    setDragging(null);
    if (!item || column.statuses.includes(item.status)) return;
    if (column.key === "encerrada") setClosing(item);
    else move(item, column.statuses[0]);
  };

  return (
    <div className="page sg-board-page">
      <header className="page-head">
        <div>
          <p className="overline">Gestão</p>
          <h1>Sugestões</h1>
          <p>O que contadores e líderes pedem para o sistema. Arraste os cartões entre as colunas ou abra um cartão para priorizar, conversar com o autor e mudar o status.</p>
        </div>
      </header>

      <div className="sg-toolbar">
        <label className="input-icon">
          <Search size={18} aria-hidden="true" />
          <input className="input" type="search" placeholder="Buscar por título, autor, grupo ou número" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Buscar sugestões" />
        </label>
        <select className="select" value={priority} onChange={(event) => setPriority(event.target.value)} aria-label="Filtrar por prioridade">
          <option value="">Todas as prioridades</option>
          {Object.entries(PRIORITY).map(([key, option]) => <option key={key} value={key}>{option.label}</option>)}
          <option value="none">Sem prioridade</option>
        </select>
        <span className="sg-stats subtle">
          <span><Flag size={14} aria-hidden="true" />{stats.open} em aberto</span>
          {stats.untriaged > 0 && <span>{stats.untriaged} sem prioridade</span>}
          {stats.unread > 0 && <span className="sg-new"><Eye size={14} aria-hidden="true" />{stats.unread} com novidade</span>}
        </span>
      </div>

      {data.loading && !data.data ? <LoadingCard lines={5} /> : data.error ? <Card><Empty title="Não foi possível carregar">{data.error.message}</Empty></Card> : items.length === 0 ? (
        <Card>
          <Empty title="Nenhuma sugestão ainda">
            Contadores e líderes enviam sugestões pelo link “Sugerir melhoria”, no rodapé do menu lateral ou em Meu perfil.
          </Empty>
        </Card>
      ) : (
        <div className="sg-board" role="list" aria-label="Quadro de sugestões">
          {columns.map((column) => (
            <section
              key={column.key}
              role="listitem"
              className={`sg-column${over === column.key ? " over" : ""}`}
              aria-label={`${column.title}, ${column.total}`}
              onDragOver={(event) => { if (dragging) { event.preventDefault(); setOver(column.key); } }}
              onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setOver(null); }}
              onDrop={(event) => { event.preventDefault(); drop(column); }}
            >
              <header>
                <span className={`sg-column-dot ${column.key}`} aria-hidden="true" />
                <h2>{column.title}</h2>
                <b>{column.total}</b>
              </header>
              {column.list.length === 0 ? <p className="sg-column-empty">{dragging ? "Solte aqui" : "Nada por aqui"}</p> : (
                <ul className="plain-list">
                  {column.list.map((item) => <BoardCard key={item.id} item={item} onOpen={setOpen} onDragStart={setDragging} />)}
                </ul>
              )}
              {column.key === "encerrada" && column.total > 12 && (
                <Button size="sm" variant="ghost" onClick={() => setAllClosed((value) => !value)}>{allClosed ? "Mostrar só as recentes" : `Ver todas (${column.total})`}</Button>
              )}
            </section>
          ))}
        </div>
      )}

      {closing && <CloseDialog item={closing} onClose={() => setClosing(null)} onConfirm={async (status, message) => { await move(closing, status, message); setClosing(null); }} />}
      {open && <Detail id={open} onClose={() => { setOpen(null); data.reload(); }} onChanged={() => window.dispatchEvent(new Event("naap-sugestoes"))} />}
    </div>
  );
}
