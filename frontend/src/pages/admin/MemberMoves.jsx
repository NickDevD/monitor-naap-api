// Editar grupo, passar carteira e mudar pessoa de grupo (migração 0046). Usado no Mapa de grupos e em
// Pessoas e acessos. Quem assume uma carteira recebe só os clientes: análises, notas, anotações, sugestões
// e tarefas continuam com o perfil de quem as fez.
import { useState } from "react";
import { ArrowRightLeft, Handshake, Pencil, Trash2 } from "lucide-react";
import { api } from "../../api.js";
import { Button, Callout, Dialog, Field, GROUP_COLORS, LoadingCard, displayName, formatCnpj, groupColor, useLoad, useToast } from "../../components/ui.jsx";
import { change } from "./shared.jsx";

function useDirectory(group, directory) {
  const loaded = useLoad(() => (directory ? Promise.resolve(directory) : api(`/api/gestao?group_id=${group.id}`)), [group.id]);
  return loaded.data;
}

function clientLabel(directory, item) {
  if (item.cnpj) {
    const entity = directory.entities.find((row) => row.cnpj === item.cnpj);
    return { title: entity?.name ?? formatCnpj(item.cnpj), detail: formatCnpj(item.cnpj) };
  }
  const city = directory.municipalities.find((row) => row.ibge === item.ibge);
  return { title: city?.name ?? item.ibge, detail: "Município inteiro" };
}

function colleaguesOf(directory, person) {
  return directory.users.filter((row) => row.enabled && row.username !== person.username);
}

export function EditGroup({ group, index = 0, onClose, onDone }) {
  const toast = useToast();
  const [name, setName] = useState(group.name);
  const current = groupColor(group, index);
  const [color, setColor] = useState(current);
  const [typed, setTyped] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const run = async (bodies, message) => {
    setBusy(true);
    setError("");
    try {
      for (const body of [].concat(bodies)) await change(body);
      toast(message);
      onDone();
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  };
  const blockers = [
    group.members.length && `${group.members.length} ${group.members.length === 1 ? "pessoa ativa" : "pessoas ativas"}`,
    group.disabled && `${group.disabled} ${group.disabled === 1 ? "conta desativada" : "contas desativadas"}`,
    (group.municipalities || group.entities) && "clientes cadastrados",
  ].filter(Boolean);

  if (deleting) {
    const ready = typed.trim().toLowerCase() === group.name.trim().toLowerCase();
    return (
      <Dialog title={`Excluir ${group.name}?`} onClose={onClose}
        footer={<><Button onClick={() => setDeleting(false)}>Voltar</Button><Button variant="danger" icon={Trash2} loading={busy} disabled={!ready}
          onClick={() => run({ operation: "delete-group", group_id: group.id, confirm_name: typed }, `${group.name} excluído.`)}>Excluir grupo</Button></>}>
        <div className="stack">
          {error && <div className="callout danger" role="alert">{error}</div>}
          <p>O grupo está vazio. Saem com ele os comunicados, rotinas e modelos que ficaram ali e o histórico do grupo. Não dá para desfazer.</p>
          <Field label={`Digite ${group.name} para confirmar`}>
            <input className="input" value={typed} onChange={(event) => setTyped(event.target.value)} autoFocus autoComplete="off" />
          </Field>
        </div>
      </Dialog>
    );
  }

  const cleaned = name.trim().replace(/\s+/g, " ");
  const renamed = cleaned !== group.name;
  const recolored = color !== group.color;
  const save = () => run([
    ...(renamed ? [{ operation: "rename-group", group_id: group.id, name: cleaned }] : []),
    ...(recolored ? [{ operation: "set-group-color", group_id: group.id, color }] : []),
  ], renamed && recolored ? "Nome e cor do grupo atualizados." : renamed ? "Nome do grupo atualizado." : "Cor do grupo atualizada.");
  return (
    <Dialog title="Editar grupo" onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="primary" icon={Pencil} loading={busy} disabled={!cleaned || (!renamed && !recolored)}
        onClick={save}>Salvar</Button></>}>
      <div className="stack">
        {error && <div className="callout danger" role="alert">{error}</div>}
        <Field label="Nome do grupo" hint="Aparece no mapa, nos filtros e para as pessoas do grupo. Não pode repetir o nome de outro grupo.">
          <input className="input" value={name} maxLength={100} onChange={(event) => setName(event.target.value)} autoFocus />
        </Field>
        <Field label="Cor do grupo" hint="Identifica o grupo no Mapa de grupos e no organograma, para todos os perfis.">
          <div className="color-picker" role="radiogroup" aria-label="Cor do grupo">
            {GROUP_COLORS.map((label, slot) => (
              <button key={label} type="button" role="radio" aria-checked={color === slot + 1} aria-pressed={color === slot + 1}
                data-group-color={slot + 1} onClick={() => setColor(slot + 1)}>
                <span className="group-swatch" aria-hidden="true" />{label}
              </button>
            ))}
          </div>
        </Field>
        <div className="danger-zone">
          <strong>Excluir grupo</strong>
          {group.deletable ? (
            <div className="spread"><span className="subtle">O grupo está vazio e pode ser excluído.</span><Button size="sm" variant="danger" icon={Trash2} onClick={() => setDeleting(true)}>Excluir</Button></div>
          ) : (
            <p className="subtle">Só um grupo vazio pode ser excluído{blockers.length ? `. Este ainda tem ${blockers.join(", ")}` : ". Este ainda guarda documentos de pessoas"}. Mude as pessoas de grupo e arquive e exclua os clientes antes.</p>
          )}
        </div>
      </div>
    </Dialog>
  );
}

export function TransferPortfolio({ group, person, directory: given, onClose, onDone }) {
  const toast = useToast();
  const directory = useDirectory(group, given);
  const [to, setTo] = useState("");
  const [skipped, setSkipped] = useState(() => new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!directory) return <Dialog title="Passar carteira" onClose={onClose}><LoadingCard lines={3} /></Dialog>;
  const items = directory.assignments.filter((row) => row.username === person.username);
  const colleagues = colleaguesOf(directory, person);
  const chosen = items.filter((row) => !skipped.has(row.id));
  const toggle = (id) => setSkipped((current) => {
    const next = new Set(current);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });
  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      await change({ operation: "transfer-portfolio", group_id: group.id, username: person.username, to_username: to,
        assignment_ids: chosen.length === items.length ? null : chosen.map((row) => row.id) });
      const receiver = colleagues.find((row) => row.username === to);
      toast(`${chosen.length === 1 ? "1 cliente passou" : `${chosen.length} clientes passaram`} para ${displayName(receiver?.name ?? to)}.`);
      onDone();
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  };
  return (
    <Dialog title={`Passar a carteira de ${displayName(person.name)}`} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="primary" icon={Handshake} loading={busy} disabled={!to || !chosen.length} onClick={submit}>Passar carteira</Button></>}>
      <div className="stack">
        {error && <div className="callout danger" role="alert">{error}</div>}
        {!items.length ? <Callout tone="info">{displayName(person.name)} não tem clientes atribuídos agora.</Callout> : !colleagues.length ? (
          <Callout tone="warning">Não há outra pessoa ativa em {group.name} para assumir a carteira. Cadastre ou mude alguém para este grupo antes.</Callout>
        ) : (
          <>
            <Field label="Quem assume">
              <select className="select" value={to} onChange={(event) => setTo(event.target.value)} autoFocus>
                <option value="">Escolha uma pessoa de {group.name}</option>
                {colleagues.map((row) => <option key={row.username} value={row.username}>{displayName(row.name)} · {row.username}</option>)}
              </select>
            </Field>
            <fieldset className="stack check-list" style={{ gap: 6 }}>
              <legend className="map-label">Clientes que passam ({chosen.length} de {items.length})</legend>
              {items.map((row) => {
                const label = clientLabel(directory, row);
                return (
                  <label key={row.id} className="check-card">
                    <input type="checkbox" checked={!skipped.has(row.id)} onChange={() => toggle(row.id)} />
                    <span><strong>{label.title}</strong><small>{label.detail}</small></span>
                  </label>
                );
              })}
            </fieldset>
            <p className="subtle" style={{ fontSize: 13.5 }}>Só os clientes mudam de dono. Análises, notas, anotações e tarefas de {displayName(person.name)} continuam no perfil de quem as fez e não ficam visíveis para quem assume.</p>
          </>
        )}
      </div>
    </Dialog>
  );
}

export function MoveMember({ group, groups, person, directory: given, onClose, onDone }) {
  const toast = useToast();
  const directory = useDirectory(group, given);
  const targets = (groups ?? []).filter((row) => row.id !== group.id && !row.directorate);
  const [destination, setDestination] = useState("");
  const [successor, setSuccessor] = useState("");
  const [lead, setLead] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!directory) return <Dialog title="Mudar de grupo" onClose={onClose}><LoadingCard lines={3} /></Dialog>;
  const items = directory.assignments.filter((row) => row.username === person.username);
  const colleagues = colleaguesOf(directory, person);
  const target = targets.find((row) => row.id === destination);
  const submit = async () => {
    setBusy(true);
    setError("");
    try {
      await change({ operation: "move-member", group_id: group.id, username: person.username, destination_group_id: destination,
        successor: items.length && successor ? successor : null, lead });
      toast(`${displayName(person.name)} agora está em ${target.name}.`);
      onDone();
    } catch (failure) {
      setError(failure.message);
      setBusy(false);
    }
  };
  return (
    <Dialog title={`Mudar ${displayName(person.name)} de grupo`} onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="primary" icon={ArrowRightLeft} loading={busy} disabled={!destination} onClick={submit}>Mudar de grupo</Button></>}>
      <div className="stack">
        {error && <div className="callout danger" role="alert">{error}</div>}
        {!targets.length ? <Callout tone="info">Não há outro grupo de trabalho. Crie um grupo no Mapa de grupos antes.</Callout> : (
          <>
            <Field label="Novo grupo">
              <select className="select" value={destination} onChange={(event) => setDestination(event.target.value)} autoFocus>
                <option value="">Escolha o grupo</option>
                {targets.map((row) => <option key={row.id} value={row.id}>{row.name}</option>)}
              </select>
            </Field>
            {items.length > 0 && (
              <Field label={`Carteira atual (${items.length} ${items.length === 1 ? "cliente" : "clientes"})`} hint={`Os clientes são de ${group.name} e ficam no grupo.`}>
                <select className="select" value={successor} onChange={(event) => setSuccessor(event.target.value)}>
                  <option value="">Deixar sem responsável em {group.name}</option>
                  {colleagues.map((row) => <option key={row.username} value={row.username}>Passar para {displayName(row.name)}</option>)}
                </select>
              </Field>
            )}
            <label className="check-card">
              <input type="checkbox" checked={lead} onChange={(event) => setLead(event.target.checked)} />
              <span><strong>Entrar como líder{target ? ` de ${target.name}` : ""}</strong><small>Sem marcar, entra como contador. A liderança no grupo atual termina com a mudança.</small></span>
            </label>
            <p className="subtle" style={{ fontSize: 13.5 }}>
              Análises, notas, anotações, sugestões e tarefas vão junto com {displayName(person.name)}. Os clientes citados nesses documentos aparecem arquivados no novo grupo, só para manter o vínculo, sem carteira nem monitoramento. A liderança de {group.name} deixa de ver esses dados; a do novo grupo passa a ver.
            </p>
          </>
        )}
      </div>
    </Dialog>
  );
}
