// Sugestões de melhoria e novas ferramentas (contador e líder). Entrada discreta: rodapé do menu e Meu perfil.
// O formulário guia o detalhamento em três passos; a Gestão responde por aqui e cada mudança chega ao sino.
import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, CheckCircle2, ClipboardPaste, Lightbulb, Paperclip, Plus, Trash2, Upload } from "lucide-react";
import { api } from "../api.js";
import {
  ACCEPT, AREAS, Attachments, Conversation, FREQUENCY, IMPACT, KINDS, KindLabel, MAX_FILE, REACH, StatusBadge, StatusTrack,
  SuggestionContent, SuggestionDialog, SuggestionFacts, fileSize,
} from "../components/suggestions.jsx";
import { Button, Card, Dialog, Empty, Field, IconButton, LoadingCard, timeAgo, useLoad, useToast } from "../components/ui.jsx";

const DRAFT_KEY = "naap-sugestao-rascunho";
const EMPTY = {
  kind: "", area: "", title: "", problem: "", current_process: "", expected: "", examples: "", rules: "",
  frequency: "", reach: "", impact: "",
};
const STEPS = ["O que é", "Detalhes", "Impacto e anexos"];

function loadDraft() {
  try {
    return { ...EMPTY, ...JSON.parse(localStorage.getItem(DRAFT_KEY) || "{}") };
  } catch {
    return { ...EMPTY };
  }
}

// Campo de texto longo com contador discreto.
function LongText({ label, hint, value, onChange, required, min = 0, rows = 4, placeholder, max = 4000 }) {
  const short = required && value.trim().length < min;
  return (
    <Field label={<>{label}{!required && <em className="sg-optional"> · opcional</em>}</>} hint={hint}>
      <textarea
        className="textarea"
        rows={rows}
        value={value}
        maxLength={max}
        placeholder={placeholder}
        required={required}
        aria-invalid={short && value ? true : undefined}
        onChange={(event) => onChange(event.target.value)}
      />
    </Field>
  );
}

function Choice({ name, options, value, onChange, columns }) {
  return (
    <div className={`sg-choices${columns ? ` cols-${columns}` : ""}`} role="radiogroup" aria-label={name}>
      {Object.entries(options).map(([key, option]) => {
        const Icon = option.icon;
        return (
          <button key={key} type="button" role="radio" aria-checked={value === key} className="sg-choice" onClick={() => onChange(key)}>
            {Icon && <Icon size={20} aria-hidden="true" />}
            <span>
              <strong>{option.label ?? option}</strong>
              {option.hint && <small>{option.hint}</small>}
            </span>
          </button>
        );
      })}
    </div>
  );
}

function Segmented({ label, options, value, onChange }) {
  return (
    <div className="field">
      <span>{label}</span>
      <div className="segmented" role="radiogroup" aria-label={label}>
        {Object.entries(options).map(([key, text]) => (
          <button key={key} type="button" role="radio" aria-checked={value === key} aria-pressed={value === key} onClick={() => onChange(key)}>{text}</button>
        ))}
      </div>
    </div>
  );
}

// Escolha local de anexos (enviados depois que a sugestão é criada). Aceita colar print com Ctrl+V.
function FilePicker({ files, setFiles, error, setError }) {
  const input = useRef(null);
  const add = useCallback((list) => {
    setError("");
    const picked = [...list].map((file) => (file.name ? file : new File([file], `print-${Date.now()}.png`, { type: file.type })));
    const big = picked.find((file) => file.size > MAX_FILE);
    if (big) setError(`${big.name} tem mais de 5 MB.`);
    setFiles((current) => [...current, ...picked.filter((file) => file.size <= MAX_FILE)].slice(0, 6));
  }, [setFiles, setError]);

  useEffect(() => {
    const onPaste = (event) => {
      const images = [...(event.clipboardData?.files ?? [])].filter((file) => file.type.startsWith("image/"));
      if (images.length) { event.preventDefault(); add(images); }
    };
    document.addEventListener("paste", onPaste);
    return () => document.removeEventListener("paste", onPaste);
  }, [add]);

  return (
    <div className="stack">
      <div className="balance-drop sg-drop" onDragOver={(event) => event.preventDefault()} onDrop={(event) => { event.preventDefault(); add(event.dataTransfer.files); }}>
        <Upload size={22} aria-hidden="true" />
        <div className="grow">
          <strong>Prints, planilhas modelo ou documentos</strong>
          <span className="subtle">Arraste aqui, escolha no computador ou cole um print com <kbd>Ctrl</kbd> + <kbd>V</kbd>. Até 6 arquivos de 5 MB.</span>
        </div>
        <Button icon={Paperclip} onClick={() => input.current?.click()}>Escolher</Button>
        <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={(event) => { add(event.target.files); event.target.value = ""; }} />
      </div>
      {error && <div className="callout danger" role="alert">{error}</div>}
      {files.length > 0 && (
        <ul className="plain-list sg-docs">
          {files.map((file, index) => (
            <li key={`${file.name}-${index}`}>
              {file.type.startsWith("image/") ? <ClipboardPaste size={18} aria-hidden="true" /> : <Paperclip size={18} aria-hidden="true" />}
              <span className="grow">{file.name}</span>
              <span className="subtle">{fileSize(file.size)}</span>
              <IconButton label={`Remover ${file.name}`} icon={Trash2} onClick={() => setFiles((current) => current.filter((_, at) => at !== index))} />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

async function uploadAll(id, files) {
  const failed = [];
  for (const file of files) {
    try {
      await api(`/api/sugestoes/${id}/arquivos?nome=${encodeURIComponent(file.name)}`, { method: "POST", file });
    } catch (error) {
      failed.push(`${file.name}: ${error.message}`);
    }
  }
  return failed;
}

function NewSuggestion({ onClose, onCreated }) {
  const toast = useToast();
  const [form, setForm] = useState(loadDraft);
  const [step, setStep] = useState(0);
  const [files, setFiles] = useState([]);
  const [fileError, setFileError] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const body = useRef(null);
  const set = (key) => (value) => setForm((current) => ({ ...current, [key]: value }));

  useEffect(() => { localStorage.setItem(DRAFT_KEY, JSON.stringify(form)); }, [form]);
  useEffect(() => { body.current?.closest(".dialog-body")?.scrollTo({ top: 0 }); }, [step]);

  const missing = [
    [!form.kind && "o tipo", !form.area && "a área", form.title.trim().length < 3 && "um título"],
    [form.problem.trim().length < 20 && "o problema (ao menos 20 caracteres)", form.current_process.trim().length < 3 && "como é feito hoje",
      form.expected.trim().length < 10 && "o que deveria acontecer (ao menos 10 caracteres)"],
    [!form.frequency && "a frequência", !form.reach && "quem usaria", !form.impact && "o impacto"],
  ].map((list) => list.filter(Boolean));

  const next = () => {
    if (missing[step].length) { setError(`Falta informar ${missing[step].join(", ")}.`); return; }
    setError("");
    setStep(step + 1);
  };

  const submit = async () => {
    if (missing[2].length) { setError(`Falta informar ${missing[2].join(", ")}.`); return; }
    setBusy(true);
    setError("");
    try {
      const created = await api("/api/sugestoes", { method: "POST", body: form });
      const failed = await uploadAll(created.id, files);
      localStorage.removeItem(DRAFT_KEY);
      if (failed.length) toast(`Sugestão #${created.number} enviada, mas ${failed.length} anexo(s) falharam: ${failed[0]}`, "error");
      else toast(`Sugestão #${created.number} enviada. Você acompanha o andamento por aqui e pelo sino.`);
      onCreated(created);
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  };

  const clear = () => { setForm({ ...EMPTY }); setStep(0); setFiles([]); setError(""); };
  const hasDraft = Object.values(form).some((value) => value);

  return (
    <Dialog
      wide
      title="Nova sugestão"
      onClose={onClose}
      footer={(
        <>
          {step === 0 && hasDraft && <Button variant="ghost" onClick={clear} style={{ marginRight: "auto" }}>Limpar rascunho</Button>}
          {step > 0 && <Button icon={ArrowLeft} onClick={() => { setError(""); setStep(step - 1); }} style={{ marginRight: "auto" }}>Voltar</Button>}
          <Button onClick={onClose}>Fechar</Button>
          {step < 2
            ? <Button variant="primary" onClick={next}>Continuar<ArrowRight size={18} aria-hidden="true" /></Button>
            : <Button variant="primary" icon={CheckCircle2} loading={busy} onClick={submit}>Enviar sugestão</Button>}
        </>
      )}
    >
      <div className="stack" ref={body}>
        <ol className="sg-steps" aria-label="Etapas">
          {STEPS.map((label, index) => (
            <li key={label} data-state={index < step ? "done" : index === step ? "now" : "off"} aria-current={index === step ? "step" : undefined}>
              <b>{index + 1}</b><span>{label}</span>
            </li>
          ))}
        </ol>

        {step === 0 && (
          <>
            <p className="muted" style={{ fontSize: 14 }}>
              Conte o que facilitaria o seu trabalho. Quem desenvolve o sistema não é da área contábil: quanto mais concreto
              for o relato, mais rápido ele vira ferramenta. O rascunho fica salvo neste navegador até você enviar.
            </p>
            <Choice name="Tipo" options={KINDS} value={form.kind} onChange={set("kind")} columns={2} />
            <div className="form-grid">
              <Field label="Parte do sistema">
                <select className="select" value={form.area} onChange={(event) => set("area")(event.target.value)}>
                  <option value="" disabled>Escolha</option>
                  {AREAS.map((area) => <option key={area} value={area}>{area}</option>)}
                </select>
              </Field>
            </div>
            <Field label="Título" hint="Uma frase curta, como se fosse o nome da ferramenta ou da melhoria.">
              <input className="input" value={form.title} maxLength={120} placeholder="Ex.: Calcular o limite de gastos com pessoal por quadrimestre" onChange={(event) => set("title")(event.target.value)} />
            </Field>
          </>
        )}

        {step === 1 && (
          <>
            <LongText
              label="Qual é o problema ou a necessidade?" required min={20} rows={4} value={form.problem} onChange={set("problem")}
              hint="O que acontece, em que momento do trabalho e por que atrapalha."
              placeholder="Ex.: Todo fechamento de quadrimestre preciso conferir o limite da LRF de cada prefeitura e faço isso manualmente…"
            />
            <LongText
              label="Como você faz isso hoje?" required min={3} rows={4} value={form.current_process} onChange={set("current_process")}
              hint="Passo a passo, sistemas, sites e planilhas usados e quanto tempo leva. Se ainda não é feito, diga isso."
              placeholder="Ex.: 1. Baixo o RREO no Siconfi. 2. Copio a receita corrente líquida para uma planilha. 3. …"
            />
            <LongText
              label="O que o sistema deveria fazer?" required min={10} rows={4} value={form.expected} onChange={set("expected")}
              hint="O resultado que você espera ver: um alerta, um cálculo, um relatório, um botão…"
              placeholder="Ex.: Mostrar o percentual de cada cliente e avisar quando passar de 51,3% (limite prudencial)."
            />
            <LongText
              label="Exemplos concretos" rows={3} value={form.examples} onChange={set("examples")}
              hint="Um caso real (cliente, valores, datas) ajuda muito a testar. Pode anexar prints no próximo passo."
            />
            <LongText
              label="Regras, normas ou cálculos envolvidos" rows={3} value={form.rules} onChange={set("rules")}
              hint="Leis, artigos, manuais (MCASP, LRF, Lei 14.133…), fórmulas e exceções que precisam ser respeitadas."
            />
          </>
        )}

        {step === 2 && (
          <>
            <Segmented label="Com que frequência isso acontece?" options={FREQUENCY} value={form.frequency} onChange={set("frequency")} />
            <Segmented label="Quem usaria?" options={REACH} value={form.reach} onChange={set("reach")} />
            <div className="field">
              <span>Qual o impacto no trabalho?</span>
              <Choice name="Impacto" options={IMPACT} value={form.impact} onChange={set("impact")} columns={3} />
            </div>
            <div className="field">
              <span>Anexos <em className="sg-optional">· opcional</em></span>
              <FilePicker files={files} setFiles={setFiles} error={fileError} setError={setFileError} />
            </div>
          </>
        )}

        {error && <div className="callout danger" role="alert">{error}</div>}
      </div>
    </Dialog>
  );
}

function Detail({ id, onClose, onChanged }) {
  const toast = useToast();
  const data = useLoad(() => api(`/api/sugestoes/${id}`), [id]);
  const [item, setItem] = useState(null);
  const [uploading, setUploading] = useState(false);
  const input = useRef(null);
  useEffect(() => { if (data.data) setItem(data.data); }, [data.data]);
  useEffect(() => { if (data.data) onChanged(); }, [data.data]); // eslint-disable-line react-hooks/exhaustive-deps

  const base = `/api/sugestoes/${id}/arquivos`;
  const closed = item && ["entregue", "recusada"].includes(item.status);

  const send = async (message) => {
    setItem(await api(`/api/sugestoes/${id}/comentarios`, { method: "POST", body: { message } }));
    onChanged();
  };

  const attach = async (list) => {
    setUploading(true);
    const big = [...list].filter((file) => file.size > MAX_FILE);
    const failed = await uploadAll(id, [...list].filter((file) => file.size <= MAX_FILE));
    setUploading(false);
    if (big.length || failed.length) toast(big.length ? `${big[0].name} tem mais de 5 MB.` : failed[0], "error");
    data.reload();
  };

  const remove = async (file) => {
    try {
      await api(`${base}/${file.id}`, { method: "DELETE" });
      data.reload();
    } catch (error) { toast(error.message, "error"); }
  };

  const withdraw = async () => {
    if (!confirm("Excluir esta sugestão? Ela ainda não foi analisada e some para a Gestão também.")) return;
    try {
      await api(`/api/sugestoes/${id}`, { method: "DELETE" });
      localStorage.removeItem(DRAFT_KEY);
      toast("Sugestão excluída.");
      onChanged();
      onClose();
    } catch (error) { toast(error.message, "error"); }
  };

  return (
    <SuggestionDialog
      item={item}
      error={data.error}
      onClose={onClose}
      side={item && (
        <>
          <section className="sg-panel">
            <h3>Status</h3>
            <div><StatusBadge status={item.status} /></div>
          </section>
          <SuggestionFacts item={item} />
          {item.status === "nova" && (
            <Button variant="ghost" size="sm" icon={Trash2} onClick={withdraw}>Excluir sugestão</Button>
          )}
        </>
      )}
    >
      {item && (
        <>
          <StatusTrack status={item.status} />
          <SuggestionContent item={item} />
          <section className="sg-section">
            <div className="spread">
              <h3>Anexos</h3>
              {!closed && item.attachments.length < 6 && (
                <Button size="sm" variant="ghost" icon={Paperclip} loading={uploading} onClick={() => input.current?.click()}>Anexar</Button>
              )}
              <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={(event) => { attach(event.target.files); event.target.value = ""; }} />
            </div>
            {item.attachments.length === 0 ? <p className="subtle" style={{ fontSize: 13 }}>Nenhum anexo.</p>
              : <Attachments items={item.attachments} base={base} onRemove={closed ? null : remove} />}
          </section>
          <section className="sg-section">
            <h3>Andamento e conversa</h3>
            <Conversation events={item.events} viewer="autor" onSend={send} placeholder="Complemente a sugestão ou responda à Gestão…" />
          </section>
        </>
      )}
    </SuggestionDialog>
  );
}

export default function Suggestions() {
  const data = useLoad(() => api("/api/sugestoes"));
  const [creating, setCreating] = useState(false);
  const [open, setOpen] = useState(null);
  const list = data.data ?? [];
  const reload = data.reload;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline">Ideias para o NAAP Monitor</p>
          <h1>Sugestões</h1>
          <p>Peça uma ferramenta nova, uma melhoria ou avise sobre algo que não funciona. A Gestão analisa, prioriza e responde por aqui.</p>
        </div>
        <Button variant="primary" icon={Plus} onClick={() => setCreating(true)}>Nova sugestão</Button>
      </header>

      {data.loading && !data.data ? <LoadingCard lines={4} /> : data.error ? <Card><Empty title="Não foi possível carregar">{data.error.message}</Empty></Card> : (
        list.length === 0 ? (
          <Card>
            <Empty title="Nenhuma sugestão ainda" action={<Button variant="primary" icon={Lightbulb} onClick={() => setCreating(true)}>Sugerir algo</Button>}>
              Pense numa tarefa repetitiva, numa planilha paralela ou num controle que hoje depende de memória. Isso costuma virar uma boa ferramenta.
            </Empty>
          </Card>
        ) : (
          <Card flush>
            <ul className="list enter">
              {list.map((item) => (
                <li key={item.id}>
                  <button type="button" className={`list-item sg-row${item.unread ? " fresh" : ""}`} onClick={() => setOpen(item.id)}>
                    <span className="sg-number">#{item.number}</span>
                    <span className="grow">
                      <strong>{item.title}</strong>
                      <span className="meta"><KindLabel kind={item.kind} /> · {item.area} · atualizada {timeAgo(item.updated_at)}{item.comments ? ` · ${item.comments} ${item.comments === 1 ? "mensagem" : "mensagens"}` : ""}</span>
                    </span>
                    {item.unread && <span className="sg-new">Novidade</span>}
                    <StatusBadge status={item.status} />
                  </button>
                </li>
              ))}
            </ul>
          </Card>
        )
      )}

      {creating && <NewSuggestion onClose={() => setCreating(false)} onCreated={(created) => { setCreating(false); reload(); setOpen(created.id); }} />}
      {open && <Detail id={open} onClose={() => { setOpen(null); reload(); }} onChanged={() => window.dispatchEvent(new Event("naap-sugestoes"))} />}
    </div>
  );
}
