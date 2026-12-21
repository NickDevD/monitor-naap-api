// Conciliação EFD-Reinf (R-4010) x empenhos pagos. O contador envia o relatório de empenhos pagos (PDF do sistema
// contábil) e os eventos R-4010 (XML ou planilha modelo); o sistema junta os dois por beneficiário e mostra só o que
// precisa de análise. Nada é alterado na origem: as correções são feitas no sistema contábil antes da transmissão.
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft, ChevronDown, ChevronRight, CircleAlert, CircleCheck, CircleX, Download, FileSpreadsheet, FileText,
  MessageSquareText, Plus, GitCompareArrows, Search, SearchX, Trash2, Upload,
} from "lucide-react";
import { api, download } from "../api.js";
import { useProfile } from "../App.jsx";
import { Link, useRouter } from "../router.jsx";
import {
  Badge, Button, Callout, Card, Dialog, Empty, Field, IconButton, LoadingCard, Metric, formatCnpj, money, number,
  timeAgo, useLoad, useToast,
} from "../components/ui.jsx";

const BASE = "/api/reinf";
const MAX_FILE = 20 * 1024 * 1024;
const STATUS = {
  divergente: ["Divergente", "danger", CircleX],
  nao_reinf: ["Não localizado na Reinf", "warning", SearchX],
  nao_contabil: ["Não localizado no contábil", "warning", SearchX],
  conferido: ["Conferido", "success", CircleCheck],
};
const MATCH = { codigo: "pelo código", cpf: "pelo CPF/CNPJ", nome: "pelo nome" };
const FILTERS = [
  ["atencao", "Precisam de análise"],
  ["divergente", "Divergentes"],
  ["nao_localizado", "Não localizados"],
  ["justificado", "Justificados"],
  ["conferido", "Conferidos"],
  ["todos", "Todos"],
];

const monthLabel = (period) => {
  const [year, month] = String(period).split("-");
  return `${month}/${year}`;
};
const signed = (value) => (value > 0 ? "+" : "") + money.format(value);

export default function Reinf() {
  const { path } = useRouter();
  const id = path.split("/")[2];
  return id ? <Detail key={id} id={id} /> : <List />;
}

function situation(item) {
  const summary = item.summary;
  if (!item.ledger_file || !item.events_file || !summary?.ready) {
    return [!item.ledger_file && !item.events_file ? "Aguardando arquivos" : `Falta ${item.ledger_file ? "a Reinf" : "o contábil"}`, "neutral"];
  }
  if (summary.attention) return [`${number.format(summary.attention)} para analisar`, "warning"];
  return ["Tudo conferido", "success"];
}

function List() {
  const toast = useToast();
  const { navigate } = useRouter();
  const list = useLoad(() => api(BASE));
  const [creating, setCreating] = useState(false);
  const [removing, setRemoving] = useState(null);

  if (list.loading && !list.data) return <div className="page"><LoadingCard lines={6} /></div>;
  if (list.error) {
    return (
      <div className="page">
        <header className="page-head"><div><h1>Conciliação Reinf</h1></div></header>
        <Card><Empty title="Não foi possível abrir a ferramenta">{list.error.message}</Empty></Card>
      </div>
    );
  }
  const { checks } = list.data;
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline"><GitCompareArrows size={14} aria-hidden="true" /> Produção contábil · versão para uso e ajustes</p>
          <h1>Conciliação Reinf</h1>
          <p>Confere os eventos R-4010 com o relatório de empenhos pagos antes da transmissão. O sistema junta os dois por
            beneficiário e mostra só o que tem diferença; nada é alterado no sistema contábil nem na Reinf.</p>
        </div>
        <Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>Nova conferência</Button>
      </header>

      <Card flush title="Suas conferências" description="Uma por cliente e competência. Cada conferência é sua; a equipe e a administração não veem os lançamentos.">
        {checks.length === 0 ? (
          <Empty title="Nenhuma conferência ainda" action={<Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>Nova conferência</Button>}>
            Escolha o cliente e o mês, envie o relatório de empenhos pagos e os eventos R-4010.
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table responsive">
              <thead><tr><th>Cliente</th><th>Competência</th><th>Situação</th><th>Atualizada</th><th className="r">Ações</th></tr></thead>
              <tbody>
                {checks.map((item) => {
                  const [label, tone] = situation(item);
                  return (
                    <tr key={item.id} className="clickable" onClick={() => navigate(`/reinf/${item.id}`)}>
                      <td className="primary-cell"><strong>{item.client}</strong>{item.cnpj && <span>{formatCnpj(item.cnpj)}</span>}</td>
                      <td data-label="Competência">{monthLabel(item.period)}</td>
                      <td data-label="Situação"><Badge tone={tone}>{label}</Badge></td>
                      <td data-label="Atualizada" className="subtle">{timeAgo(item.updated_at)}</td>
                      <td data-label="Ações" className="r" onClick={(event) => event.stopPropagation()}>
                        <IconButton label="Excluir conferência" icon={Trash2} onClick={() => setRemoving(item)} />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      {creating && <CreateDialog onClose={() => setCreating(false)} onDone={(item) => navigate(`/reinf/${item.id}`)} />}
      {removing && <DeleteDialog item={removing} onClose={() => setRemoving(null)} onDone={() => { setRemoving(null); list.reload(); toast("Conferência excluída."); }} />}
    </div>
  );
}

function CreateDialog({ onClose, onDone }) {
  const profile = useProfile();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const today = new Date();
  const previous = new Date(today.getFullYear(), today.getMonth() - 1, 1);
  const defaultMonth = `${previous.getFullYear()}-${String(previous.getMonth() + 1).padStart(2, "0")}`;
  const maxMonth = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}`;
  const clients = useMemo(() => (profile.municipalities ?? []).flatMap((city) => [
    ...(city.municipal_scope ? [{ value: city.code, label: `${city.name} (município)` }] : []),
    ...city.entities.map((entity) => ({ value: `${city.code}|${entity.cnpj}`, label: `${entity.name} · ${city.name}` })),
  ]), [profile.municipalities]);

  const submit = async (event) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget));
    const [ibge, cnpj] = String(form.client).split("|");
    const [year, month] = String(form.period).split("-").map(Number);
    setBusy(true);
    setError("");
    try {
      onDone(await api(BASE, { method: "POST", body: { ibge, cnpj: cnpj || null, year, month } }));
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  };

  return (
    <Dialog title="Nova conferência da Reinf" onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="primary" type="submit" form="reinf-form" loading={busy} disabled={!clients.length}>Abrir conferência</Button></>}>
      {clients.length === 0 ? (
        <Empty title="Sua carteira está vazia" action={<Link className="btn primary" to="/carteira">Abrir minha carteira</Link>}>
          Adicione o município ou a entidade à sua carteira para conferir a Reinf.
        </Empty>
      ) : (
        <form id="reinf-form" className="stack" onSubmit={submit}>
          <Field label="Cliente (contribuinte da Reinf)">
            <select name="client" className="select" required defaultValue={clients[0].value}>
              {clients.map((client) => <option key={client.value} value={client.value}>{client.label}</option>)}
            </select>
          </Field>
          <Field label="Competência" hint="Mês do pagamento (fato gerador do R-4010). Se já existir conferência do cliente neste mês, ela é aberta.">
            <input name="period" type="month" className="input" required defaultValue={defaultMonth} max={maxMonth} min="2018-01" />
          </Field>
          {error && <Callout tone="danger">{error}</Callout>}
        </form>
      )}
    </Dialog>
  );
}

function DeleteDialog({ item, onClose, onDone }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const remove = async () => {
    setBusy(true);
    try {
      await api(`${BASE}/${item.id}`, { method: "DELETE" });
      onDone();
    } catch (failure) {
      toast(failure.message, "error");
      setBusy(false);
    }
  };
  return (
    <Dialog title="Excluir conferência" onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="danger" icon={Trash2} loading={busy} onClick={remove}>Excluir</Button></>}>
      <p>A conferência de <strong>{item.client}</strong> ({monthLabel(item.period)}) será apagada com os lançamentos lidos e as justificativas. Não dá para desfazer.</p>
    </Dialog>
  );
}

// ---------- Detalhe ----------

function Detail({ id }) {
  const toast = useToast();
  const [item, setItem] = useState(null);
  const [error, setError] = useState(null);
  const [removing, setRemoving] = useState(false);
  const { navigate } = useRouter();

  useEffect(() => {
    let active = true;
    api(`${BASE}/${id}`).then((data) => active && setItem(data), (failure) => active && setError(failure));
    return () => { active = false; };
  }, [id]);

  if (error) {
    return (
      <div className="page">
        <header className="page-head"><div><BackLink /><h1>Conciliação Reinf</h1></div></header>
        <Card><Empty title="Conferência indisponível">{error.message}</Empty></Card>
      </div>
    );
  }
  if (!item) return <div className="page"><LoadingCard lines={6} /></div>;

  const { result } = item;
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <BackLink />
          <h1>{item.client}</h1>
          <p>Competência {monthLabel(item.period)}{item.cnpj ? ` · ${formatCnpj(item.cnpj)}` : ""}</p>
        </div>
        <div className="row">
          {result.ready && <Button icon={Download} onClick={() => download(`${BASE}/${id}/planilha`).catch((failure) => toast(failure.message, "error"))}>Baixar Excel</Button>}
          <IconButton label="Excluir conferência" icon={Trash2} onClick={() => setRemoving(true)} />
        </div>
      </header>

      <div className="grid grid-2">
        <Source item={item} side="contabil" onChange={setItem} />
        <Source item={item} side="reinf" onChange={setItem} />
      </div>

      {item.warnings.map((warning) => <Callout key={warning} tone="warning">{warning}</Callout>)}

      {item.ledger_info && <Elements item={item} onChange={setItem} />}

      {result.ready ? <Result item={item} onChange={setItem} /> : (
        <Card>
          <Empty title="Envie os dois arquivos">
            A conferência aparece aqui assim que o relatório de empenhos pagos e os eventos R-4010 do mesmo mês estiverem lidos.
          </Empty>
        </Card>
      )}

      {removing && <DeleteDialog item={item} onClose={() => setRemoving(false)} onDone={() => { toast("Conferência excluída."); navigate("/reinf"); }} />}
    </div>
  );
}

function BackLink() {
  return <Link to="/reinf" className="btn ghost sm" style={{ marginLeft: -12, marginBottom: 8 }}><ArrowLeft size={16} aria-hidden="true" /> Conferências</Link>;
}

const SOURCES = {
  contabil: {
    title: "1. Empenhos pagos (sistema contábil)",
    description: "Relatório \"Empenhos pagos\" do mês em PDF, agrupado por elemento e fornecedor, como sai do sistema.",
    accept: ".pdf,application/pdf",
    file: "ledger_file", at: "ledger_at", info: "ledger_info",
  },
  reinf: {
    title: "2. Eventos R-4010 (Reinf)",
    description: "XML dos eventos (solto, lote ou .zip) ou a planilha modelo preenchida (.xlsx ou .csv).",
    accept: ".xml,.zip,.xlsx,.xlsm,.csv,text/xml,application/xml,application/zip,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv",
    file: "events_file", at: "events_at", info: "events_info",
  },
};

function Source({ item, side, onChange }) {
  const toast = useToast();
  const input = useRef(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const meta = SOURCES[side];
  const info = item[meta.info];

  const send = async (files) => {
    const file = files?.[0];
    if (input.current) input.current.value = "";
    if (!file) return;
    if (file.size > MAX_FILE) {
      setError(`${file.name} passa de 20 MB.`);
      return;
    }
    setBusy(true);
    setError("");
    try {
      onChange(await api(`${BASE}/${item.id}/${side}?nome=${encodeURIComponent(file.name)}`, { method: "POST", file }));
      toast(side === "contabil" ? "Relatório lido e conferido com os totais." : "Eventos da Reinf lidos.");
    } catch (failure) {
      setError(failure.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title={meta.title} description={meta.description}>
      <div className="stack">
        {item[meta.file] && info && (
          <div className="list-item reinf-source">
            {side === "contabil" ? <FileText size={20} aria-hidden="true" /> : <FileSpreadsheet size={20} aria-hidden="true" />}
            <div className="grow">
              <strong>{item[meta.file]}</strong>
              {side === "contabil" ? (
                <span className="meta">
                  {info.entity ?? "Entidade não identificada"}{info.start ? ` · ${info.start.split("-").reverse().join("/")} a ${info.end.split("-").reverse().join("/")}` : ""}
                  {` · ${number.format(info.rows)} fornecedores · total ${money.format(info.total)}`}
                </span>
              ) : (
                <span className="meta">
                  {info.kind === "xml" ? "XML" : "Planilha"} · {number.format(info.rows)} lançamentos
                  {info.periods?.length ? ` · período de apuração ${info.periods.join(", ")}` : ""}
                </span>
              )}
              <span className="meta">Lido {timeAgo(item[meta.at])}</span>
            </div>
          </div>
        )}
        <div className="balance-drop" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); send(event.dataTransfer.files); }}>
          {busy ? <span className="spinner" aria-hidden="true" /> : <Upload size={22} aria-hidden="true" />}
          <div className="grow">
            <strong>{busy ? "Lendo o arquivo…" : item[meta.file] ? "Trocar o arquivo" : "Arraste o arquivo ou escolha no computador"}</strong>
            <span className="subtle">{item[meta.file] ? "O novo arquivo substitui o anterior; as justificativas ficam." : "Até 20 MB."}</span>
          </div>
          <Button icon={Upload} disabled={busy} onClick={() => input.current?.click()}>Escolher</Button>
          <input ref={input} type="file" accept={meta.accept} hidden onChange={(event) => send(event.target.files)} />
        </div>
        {side === "reinf" && (
          <p className="subtle" style={{ fontSize: 13, margin: 0 }}>
            Sem XML? <button type="button" className="link-button" onClick={() => download(`${BASE}/modelo.xlsx`).catch((failure) => toast(failure.message, "error"))}>Baixe a planilha modelo</button> e preencha com a grade dos eventos (código do fornecedor, CPF, natureza e valor bruto).
          </p>
        )}
        {error && <Callout tone="danger">{error}</Callout>}
      </div>
    </Card>
  );
}

function Elements({ item, onChange }) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const chosen = new Set(item.elements);
  const toggle = async (code) => {
    const next = new Set(chosen);
    if (next.has(code)) next.delete(code); else next.add(code);
    setBusy(true);
    try {
      onChange(await api(`${BASE}/${item.id}/elementos`, { method: "PUT", body: { elements: [...next] } }));
    } catch (failure) {
      toast(failure.message, "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card title="Elementos de despesa que entram na conferência"
      description="Marque os elementos com pagamentos que devem estar no R-4010 (pessoa física). Folha, obrigações patronais e pessoa jurídica normalmente ficam de fora. A escolha vale para as próximas conferências deste cliente.">
      <div className="reinf-elements" aria-busy={busy}>
        {item.ledger_info.elements.map((element) => (
          <label key={element.code} className="reinf-element" data-on={chosen.has(element.code)}>
            <input type="checkbox" checked={chosen.has(element.code)} disabled={busy} onChange={() => toggle(element.code)} />
            <span className="grow">
              <strong>{element.code} · {element.name || "Elemento"}</strong>
              <span className="meta">{number.format(element.suppliers)} fornecedor{element.suppliers === 1 ? "" : "es"} · {money.format(element.total)}</span>
            </span>
          </label>
        ))}
      </div>
    </Card>
  );
}

function matches(group, filter) {
  if (filter === "todos") return true;
  if (filter === "justificado") return Boolean(group.justification);
  if (filter === "atencao") return group.status !== "conferido" && !group.justification;
  if (filter === "nao_localizado") return group.status === "nao_reinf" || group.status === "nao_contabil";
  return group.status === filter;
}

function Result({ item, onChange }) {
  const { groups, summary } = item.result;
  const [filter, setFilter] = useState(summary.attention ? "atencao" : "todos");
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(null);
  const counts = useMemo(() => Object.fromEntries(FILTERS.map(([key]) => [key, groups.filter((group) => matches(group, key)).length])), [groups]);
  const term = query.trim().toLowerCase();
  const digits = term.replace(/\D/g, "");
  const shown = groups.filter((group) => matches(group, filter) && (!term
    || group.name.toLowerCase().includes(term)
    || (digits && (group.codes.some((code) => code === digits) || group.docs.some((doc) => doc?.replace(/\D/g, "").includes(digits))))));
  const difference = summary.paid - summary.gross;

  return (
    <>
      <div className="reinf-metrics">
        <Metric icon={CircleAlert} tone={summary.attention ? "warning" : "success"} label="Precisam de análise" value={number.format(summary.attention)}
          hint={summary.justified ? `${number.format(summary.justified)} justificado(s)` : "Divergentes e não localizados"} onClick={() => setFilter("atencao")} />
        <Metric icon={CircleX} tone="danger" label="Divergentes" value={number.format(summary.counts.divergente)} onClick={() => setFilter("divergente")} />
        <Metric icon={SearchX} tone="warning" label="Não localizados" value={number.format(summary.counts.nao_reinf + summary.counts.nao_contabil)}
          hint={`${number.format(summary.counts.nao_reinf)} sem evento · ${number.format(summary.counts.nao_contabil)} sem pagamento`} onClick={() => setFilter("nao_localizado")} />
        <Metric icon={CircleCheck} tone="success" label="Conferidos" value={number.format(summary.counts.conferido)} onClick={() => setFilter("conferido")} />
      </div>
      <Callout tone={Math.abs(difference) < 0.005 ? "success" : "info"}>
        Pago nos elementos marcados: <strong>{money.format(summary.paid)}</strong> · bruto nos eventos R-4010: <strong>{money.format(summary.gross)}</strong>
        {Math.abs(difference) >= 0.005 && <> · diferença <strong>{signed(difference)}</strong></>}
      </Callout>

      <Card flush>
        <div className="reinf-toolbar">
          <div className="segmented" role="group" aria-label="Filtrar beneficiários">
            {FILTERS.map(([key, text]) => (
              <button key={key} type="button" aria-pressed={filter === key} onClick={() => setFilter(key)}>{text} ({number.format(counts[key])})</button>
            ))}
          </div>
          <div className="input-icon reinf-search">
            <Search size={16} aria-hidden="true" />
            <input className="input" type="search" placeholder="Nome, código ou CPF" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Buscar beneficiário" />
          </div>
        </div>
        {shown.length === 0 ? (
          <Empty title={filter === "atencao" ? "Nada para analisar" : "Nenhum beneficiário neste filtro"}>
            {filter === "atencao" ? "Todos os beneficiários conferem ou já foram justificados. Pode seguir para a gravação e o envio dos eventos." : "Mude o filtro ou a busca."}
          </Empty>
        ) : (
          <div className="table-wrap">
            <table className="table responsive reinf-table">
              <thead>
                <tr><th aria-label="Abrir" /><th>Situação</th><th>Beneficiário</th><th className="r">Contábil</th><th className="r">Reinf (bruto)</th><th className="r">Diferença</th></tr>
              </thead>
              <tbody>
                {shown.map((group) => (
                  <Fragment key={group.key}>
                    <Row group={group} open={open === group.key} onToggle={() => setOpen(open === group.key ? null : group.key)} />
                    {open === group.key && (
                      <tr className="reinf-detail-row"><td colSpan={6}><GroupDetail item={item} group={group} onChange={onChange} /></td></tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </>
  );
}

function Row({ group, open, onToggle }) {
  const [label, tone, Icon] = STATUS[group.status];
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <tr className="clickable" onClick={onToggle} aria-expanded={open}>
      <td className="reinf-chevron"><Chevron size={16} aria-hidden="true" /></td>
      <td data-label="Situação">
        <span className="reinf-status"><Icon size={16} aria-hidden="true" className={`tone-${tone}`} />
          {group.justification ? <Badge tone="info">Justificado</Badge> : <Badge tone={tone}>{label}</Badge>}
        </span>
      </td>
      <td className="primary-cell">
        <strong>{group.name}</strong>
        <span>
          {[group.codes.length ? `cód. ${group.codes.join(", ")}` : null, group.docs.filter(Boolean).join(", ") || null,
            group.match ? `ligado ${MATCH[group.match]}` : null].filter(Boolean).join(" · ")}
          {group.notes.length > 0 && <> · <span className="reinf-notes-count"><CircleAlert size={13} aria-hidden="true" /> {group.notes.length} aviso{group.notes.length > 1 ? "s" : ""}</span></>}
        </span>
      </td>
      <td data-label="Contábil" className="r num">{group.ledger.length ? money.format(group.paid || group.paid_other) : "—"}</td>
      <td data-label="Reinf (bruto)" className="r num">{group.events.length ? money.format(group.gross) : "—"}</td>
      <td data-label="Diferença" className={`r num ${group.difference ? "reinf-diff" : ""}`}>{group.difference ? signed(group.difference) : "—"}</td>
    </tr>
  );
}

function GroupDetail({ item, group, onChange }) {
  const toast = useToast();
  const [text, setText] = useState(group.justification?.text ?? "");
  const [busy, setBusy] = useState(false);
  const path = `${BASE}/${item.id}/justificativas/${encodeURIComponent(group.key)}`;
  const save = async () => {
    setBusy(true);
    try {
      onChange(await api(path, { method: "PUT", body: { text } }));
      toast("Justificativa salva.");
    } catch (failure) {
      toast(failure.message, "error");
    } finally {
      setBusy(false);
    }
  };
  const clear = async () => {
    setBusy(true);
    try {
      onChange(await api(path, { method: "DELETE" }));
      setText("");
    } catch (failure) {
      toast(failure.message, "error");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="reinf-detail">
      {group.notes.length > 0 && (
        <ul className="reinf-notes">
          {group.notes.map((note) => <li key={note}><CircleAlert size={15} aria-hidden="true" /> {note}</li>)}
        </ul>
      )}
      <div className="grid grid-2">
        <div>
          <h3 className="reinf-sub">Empenhos pagos</h3>
          {group.ledger.length === 0 ? <p className="subtle">Nenhum pagamento no relatório.</p> : (
            <div className="table-wrap"><table className="table compact">
              <thead><tr><th>Elemento</th><th>Nome no relatório</th><th className="r">Pago</th></tr></thead>
              <tbody>
                {group.ledger.map((row, index) => (
                  <tr key={index} className={item.elements.includes(row.element) ? "" : "subtle"}>
                    <td>{row.element}{item.elements.includes(row.element) ? "" : " (não marcado)"}</td>
                    <td>{row.name}{row.code ? ` (cód. ${row.code})` : ""}</td>
                    <td className="r num">{money.format(row.amount)}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          )}
        </div>
        <div>
          <h3 className="reinf-sub">Eventos R-4010</h3>
          {group.events.length === 0 ? <p className="subtle">Nenhum evento para este beneficiário.</p> : (
            <div className="table-wrap"><table className="table compact">
              <thead><tr><th>Natureza</th><th>Data</th><th>Empenho</th><th className="r">Bruto</th><th className="r">IR</th></tr></thead>
              <tbody>
                {group.events.map((row, index) => (
                  <tr key={index}>
                    <td>{row.nature ?? "—"}</td>
                    <td>{row.date ? row.date.split("-").reverse().join("/") : "—"}</td>
                    <td>{[row.commitment, row.settlement, row.installment].filter(Boolean).join("/") || "—"}</td>
                    <td className="r num">{money.format(row.gross)}</td>
                    <td className="r num">{money.format(row.tax)}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          )}
        </div>
      </div>
      {group.status !== "conferido" && (
        <div className="stack reinf-justify">
          <Field label="Justificativa (opcional)" hint="Use quando a diferença está certa, por exemplo pagamento fora do R-4010 ou valor isento. O item sai da lista de análise, mas continua marcado no Excel.">
            <textarea className="textarea" rows={2} maxLength={1000} value={text} onChange={(event) => setText(event.target.value)} />
          </Field>
          <div className="row">
            <Button icon={MessageSquareText} loading={busy} disabled={text.trim().length < 3 || text.trim() === (group.justification?.text ?? "")} onClick={save}>Salvar justificativa</Button>
            {group.justification && <Button variant="ghost" disabled={busy} onClick={clear}>Remover justificativa</Button>}
          </div>
        </div>
      )}
    </div>
  );
}
