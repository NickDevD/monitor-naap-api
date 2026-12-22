import { useMemo, useState } from "react";
import { AlertTriangle, ArrowRightLeft, Briefcase, Building2, Copy, Crown, FileUp, FolderPlus, Handshake, Landmark, Pencil, Search, UserPlus, Users } from "lucide-react";
import { api } from "../../api.js";
import { Link } from "../../router.jsx";
import { Badge, Button, Callout, Card, Dialog, Empty, Field, IconButton, LoadingCard, Metric, displayName, initials, number, useLoad, useToast, groupColor } from "../../components/ui.jsx";
import { change, usernameFor } from "./shared.jsx";
import { NewGroup, NewPerson } from "./CreateDialogs.jsx";
import { EditGroup, MoveMember, TransferPortfolio } from "./MemberMoves.jsx";
import { generatePassword } from "../../components/PasswordForm.jsx";

// ---------- Texto livre -> estrutura ----------

const byName = new Intl.Collator("pt-BR", { sensitivity: "base" });
const fold = (value) => value.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/\s+/g, " ").trim();


// "Grupo A: Laura, Matheus e Fabio Henrique (líder)" -> { name, people: [{ name, lead }] }
export function parseStructure(text) {
  const groups = [];
  for (const line of text.split(/\r?\n/)) {
    const match = line.match(/^\s*([^:]+?)\s*:\s*(.+?)\s*\.?\s*$/);
    if (!match) continue;
    const people = match[2]
      .split(/\s*[,;]\s*|\s+e\s+/i)
      .map((item) => {
        const lead = /\(([^)]*(l[ií]der|[ií]der|lideran[cç]a)[^)]*)\)/i.test(item);
        const name = item.replace(/\([^)]*\)/g, "").replace(/\s+/g, " ").trim();
        return { name, lead };
      })
      .filter((person) => person.name);
    if (people.length) groups.push({ name: match[1].replace(/\s+/g, " ").trim(), people });
  }
  return groups;
}

// Cruza o texto com o cadastro atual: o que já existe é mantido, só o que falta é criado.
function plan(parsed, map, overrides) {
  const taken = new Map(map.flatMap((group) => group.members.map((member) => [member.username, group])));
  const used = new Set(taken.keys());
  return parsed.map((entry) => {
    const existing = map.find((group) => fold(group.name) === fold(entry.name));
    const people = entry.people.map((person) => {
      const key = `${fold(entry.name)}|${fold(person.name)}`;
      const member = existing?.members.find((item) => fold(displayName(item.name)) === fold(person.name));
      if (member) {
        return { ...person, key, username: member.username, action: person.lead && !member.lead ? "promote" : "keep" };
      }
      let username = overrides[key] ?? usernameFor(person.name);
      if (!overrides[key]) {
        for (let suffix = 2; used.has(username); suffix += 1) username = `${usernameFor(person.name)}.${suffix}`;
      }
      const elsewhere = taken.get(username);
      if (elsewhere && elsewhere !== existing) return { ...person, key, username, action: "conflict", elsewhere: elsewhere.name };
      used.add(username);
      return { ...person, key, username, action: "create" };
    });
    return { name: entry.name, group: existing, people };
  });
}

const ACTION = {
  create: ["Novo cadastro", "success"],
  promote: ["Vira líder", "lider"],
  keep: ["Já cadastrado", "neutral"],
  conflict: ["Login em outro grupo", "danger"],
};

const EXAMPLE = `Grupo A: Laura, Matheus, Vivian e Fabio Henrique (líder)
Grupo B: Vanessa (líder), Dayana, Ingrid, Mércia e Paula`;

function ImportDialog({ map, onClose, onDone }) {
  const toast = useToast();
  const [text, setText] = useState("");
  const [overrides, setOverrides] = useState({});
  const [renew, setRenew] = useState(false);
  const [changeOnLogin, setChangeOnLogin] = useState(true);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const steps = useMemo(() => plan(parseStructure(text), map, overrides), [text, map, overrides]);
  const counted = renew ? ["create", "promote", "keep"] : ["create", "promote"];
  const existing = steps.reduce((total, entry) => total + entry.people.filter((person) => ["keep", "promote"].includes(person.action)).length, 0);
  const pending = steps.reduce((total, entry) => total + entry.people.filter((person) => counted.includes(person.action)).length, 0)
    + steps.filter((entry) => !entry.group).length;
  const invalid = steps.some((entry) => entry.people.some((person) => person.action === "create" && !/^[a-z0-9][a-z0-9._-]{2,63}$/.test(person.username)));

  const apply = async () => {
    setBusy(true);
    const created = [];
    const failures = [];
    const known = new Set(map.map((group) => group.id));
    for (const entry of steps) {
      let groupId = entry.group?.id;
      try {
        if (!groupId) {
          await change({ operation: "create-group", name: entry.name });
          const groups = await api("/api/gestao");
          groupId = groups.find((group) => !known.has(group.id) && fold(group.name) === fold(entry.name))?.id;
          if (!groupId) throw new Error("O grupo foi criado, mas não apareceu na lista.");
          known.add(groupId);
        }
      } catch (failure) {
        failures.push(`${entry.name}: ${failure.message}`);
        continue;
      }
      for (const person of entry.people) {
        try {
          if (person.action === "create") {
            const password = generatePassword();
            await change({
              operation: "create-account", group_id: groupId, username: person.username, name: person.name,
              password, role: person.lead ? "team-lead" : "accountant", change_on_login: changeOnLogin,
            });
            created.push({ group: entry.name, name: person.name, username: person.username, password, lead: person.lead });
          } else if (person.action === "promote" || person.action === "keep") {
            if (person.action === "promote") {
              await change({ operation: "set-role", group_id: groupId, username: person.username, role: "team-lead" });
            }
            if (renew) {
              const password = generatePassword();
              await change({ operation: "set-password", group_id: groupId, username: person.username, password, change_on_login: changeOnLogin });
              created.push({ group: entry.name, name: person.name, username: person.username, password, lead: person.lead, renewed: true });
            }
          }
        } catch (failure) {
          failures.push(`${person.name} (${entry.name}): ${failure.message}`);
        }
      }
    }
    setBusy(false);
    setResult({ created, failures, provisional: changeOnLogin });
    onDone();
  };

  if (result) {
    const sheet = ["Grupo\tNome\tLogin\tSenha inicial", ...result.created.map((item) => `${item.group}\t${item.name}\t${item.username}\t${item.password}`)].join("\n");
    const copy = async () => {
      try {
        await navigator.clipboard.writeText(sheet);
      } catch {
        document.getElementById("import-sheet")?.select();
        document.execCommand("copy");
      }
      toast("Acessos copiados. Cole numa planilha ou documento seguro.");
    };
    return (
      <Dialog wide title="Estrutura importada" onClose={onClose}
        footer={<><Button icon={Copy} disabled={!result.created.length} onClick={copy}>Copiar acessos</Button><Button variant="primary" onClick={onClose}>Concluir</Button></>}>
        <div className="stack">
          {result.failures.length > 0 && (
            <Callout tone="danger"><strong>Alguns itens não foram cadastrados:</strong><ul className="plain-list">{result.failures.map((item) => <li key={item}>{item}</li>)}</ul></Callout>
          )}
          {result.created.length ? (
            <>
              <Callout tone="warning">As senhas iniciais aparecem <strong>só agora</strong>. Copie a lista e entregue cada acesso por um canal seguro. {result.provisional ? "São provisórias: no primeiro acesso, cada pessoa cria a própria senha." : "Continuam valendo até a administração definir outras."}</Callout>
              <div className="table-wrap">
                <table className="table">
                  <thead><tr><th>Grupo</th><th>Nome</th><th>Login</th><th>Senha inicial</th></tr></thead>
                  <tbody>{result.created.map((item) => (
                    <tr key={item.username}><td>{item.group}</td><td>{item.name}{item.lead && <> <Badge tone="lider">Líder</Badge></>}{item.renewed && <> <Badge tone="info">Senha renovada</Badge></>}</td><td className="mono">{item.username}</td><td className="mono">{item.password}</td></tr>
                  ))}</tbody>
                </table>
              </div>
              <textarea id="import-sheet" className="sr-only" readOnly value={sheet} aria-label="Lista de acessos" />
            </>
          ) : !result.failures.length && <Callout tone="success">Tudo já estava cadastrado. Nenhuma conta nova foi criada.</Callout>}
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog wide title="Importar estrutura de grupos" onClose={onClose}
      footer={<><Button onClick={onClose}>Cancelar</Button><Button variant="primary" icon={UserPlus} loading={busy} disabled={!pending || invalid} onClick={apply}>{pending ? `Aplicar ${number.format(pending)} ${pending === 1 ? "alteração" : "alterações"}` : "Nada a aplicar"}</Button></>}>
      <div className="stack">
        <Field label="Uma linha por grupo" hint="Separe as pessoas por vírgula ou “e”. Marque quem lidera com (líder). Nada é apagado: grupos e pessoas que já existem são mantidos.">
          <textarea className="textarea mono" rows={6} value={text} onChange={(event) => setText(event.target.value)} placeholder={EXAMPLE} autoFocus spellCheck={false} />
        </Field>
        {steps.length > 0 && (
          <div className="import-preview">
            {steps.map((entry) => (
              <section key={entry.name} className="import-group">
                <header>
                  <strong>{entry.name}</strong>
                  <Badge tone={entry.group ? "neutral" : "success"}>{entry.group ? "Grupo existente" : "Novo grupo"}</Badge>
                </header>
                <ul>
                  {entry.people.map((person) => {
                    const [label, tone] = ACTION[person.action];
                    return (
                      <li key={person.key}>
                        <span className={`avatar sm ${person.lead ? "" : "plum"}`} aria-hidden="true">{initials(person.name)}</span>
                        <div className="import-person">
                          <strong>{person.name}</strong>
                          <span className="subtle">{person.lead ? "Contador-líder" : "Contador"}{person.elsewhere ? ` · já existe em ${person.elsewhere}` : ""}</span>
                        </div>
                        {person.action === "create" ? (
                          <input className="input input-sm mono" aria-label={`Login de ${person.name}`} value={person.username} spellCheck={false} autoCapitalize="none"
                            onChange={(event) => setOverrides((current) => ({ ...current, [person.key]: event.target.value.trim().toLowerCase() }))} />
                        ) : <span className="mono subtle">{person.username}</span>}
                        <Badge tone={tone}>{label}</Badge>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ))}
          </div>
        )}
        {existing > 0 && (
          <label className="check-card">
            <input type="checkbox" checked={renew} onChange={(event) => setRenew(event.target.checked)} />
            <span><strong>Gerar nova senha para quem já está cadastrado ({number.format(existing)})</strong><small>As senhas atuais dessas pessoas deixam de valer e as sessões abertas são encerradas.</small></span>
          </label>
        )}
        {pending > 0 && (
          <label className="check-card">
            <input type="checkbox" checked={changeOnLogin} onChange={(event) => setChangeOnLogin(event.target.checked)} />
            <span><strong>Alterar senha ao logar</strong><small>No primeiro acesso, cada pessoa precisa criar a própria senha antes de usar o sistema.</small></span>
          </label>
        )}
        {invalid && <Callout tone="danger">Logins precisam ter de 3 a 64 caracteres: letras minúsculas sem acento, números, ponto, hífen ou sublinhado.</Callout>}
      </div>
    </Dialog>
  );
}

// ---------- Mapa ----------

function Member({ member, highlight, onAction }) {
  const clients = member.clients;
  const cities = new Set(clients.map((client) => client.city)).size;
  return (
    <li className={`map-member${member.lead ? " lead" : ""}${highlight ? " hit" : ""}`}>
      <details>
        <summary>
          <span className={`avatar sm ${member.lead ? "" : "plum"}`} aria-hidden="true">{initials(member.name)}</span>
          <span className="map-member-name">
            <strong>{displayName(member.name)}{member.director && <> <Badge tone="diretor">Diretor</Badge></>}</strong>
            <span className="subtle mono">{member.username}</span>
          </span>
          <span className="map-count" title={`${clients.length} ${clients.length === 1 ? "cliente atribuído" : "clientes atribuídos"}`}>
            <Briefcase size={14} aria-hidden="true" />{number.format(clients.length)}
          </span>
        </summary>
        {clients.length ? (
          <ul className="map-clients">
            {clients.map((client, index) => (
              <li key={index}><strong>{client.city}</strong><span className="subtle">{client.entity ?? "Município inteiro"}</span></li>
            ))}
          </ul>
        ) : <p className="subtle map-empty">Sem carteira atribuída.</p>}
        {clients.length > 0 && <p className="subtle map-empty">{number.format(cities)} {cities === 1 ? "município" : "municípios"} na carteira.</p>}
        {onAction && (
          <div className="map-member-actions">
            <Button size="sm" variant="ghost" icon={ArrowRightLeft} onClick={() => onAction("move", member)}>Mudar de grupo</Button>
            {clients.length > 0 && <Button size="sm" variant="ghost" icon={Handshake} onClick={() => onAction("transfer", member)}>Passar carteira</Button>}
          </div>
        )}
      </details>
    </li>
  );
}

function GroupColumn({ group, index, query, onAction }) {
  const members = [...group.members].sort((a, b) => byName.compare(a.name, b.name));
  const leads = members.filter((member) => member.lead);
  const team = members.filter((member) => !member.lead);
  const hit = (member) => Boolean(query) && fold(`${member.name} ${member.username}`).includes(query);
  const label = group.name.replace(/^grupo\s+/i, "").trim();
  return (
    <article className="card map-group" data-group-color={groupColor(group, index)}>
      <header className="map-group-head">
        <span className="map-seal" aria-hidden="true">{label.length <= 3 ? label.toUpperCase() : initials(label)}</span>
        <div>
          <h2>{group.name}</h2>
          <p className="subtle">
            {number.format(group.members.length)} {group.members.length === 1 ? "pessoa" : "pessoas"} · {number.format(group.municipalities)} mun. · {number.format(group.entities)} ent.
          </p>
        </div>
        <IconButton className="map-edit" label={`Editar ${group.name}`} icon={Pencil} onClick={() => onAction("edit", null)} />
      </header>

      <section aria-label="Liderança">
        <p className="map-label"><Crown size={14} aria-hidden="true" /> Liderança</p>
        {leads.length ? <ul className="map-list">{leads.map((member) => <Member key={member.username} member={member} highlight={hit(member)} onAction={onAction} />)}</ul> : (
          <p className="map-warning"><AlertTriangle size={16} aria-hidden="true" /> Sem líder definido</p>
        )}
      </section>

      <section aria-label="Contadores">
        <p className="map-label"><Users size={14} aria-hidden="true" /> Contadores · {number.format(team.length)}</p>
        {team.length ? <ul className="map-list">{team.map((member) => <Member key={member.username} member={member} highlight={hit(member)} onAction={onAction} />)}</ul> : (
          <p className="subtle map-empty">Nenhum contador neste grupo.</p>
        )}
      </section>

      <footer className="map-group-foot">
        <Link to={`/gestao/pessoas?grupo=${group.id}`}>Pessoas e carteiras</Link>
        <Link to={`/gestao/estrutura?grupo=${group.id}`}>Clientes</Link>
      </footer>
    </article>
  );
}

// Diretoria: fora dos grupos de trabalho; cada diretor tem a própria carteira em Minha carteira.
function Directorate({ group, query }) {
  const members = [...group.members].sort((a, b) => byName.compare(a.name, b.name));
  return (
    <section className="card map-directorate" aria-label="Diretoria">
      <div>
        <p className="map-label"><Landmark size={14} aria-hidden="true" /> Diretoria</p>
        <p className="subtle">Fora dos grupos de trabalho. Acompanha as licitações de todos os clientes da empresa e mantém a própria carteira em Minha carteira.</p>
      </div>
      {members.length ? (
        <ul className="map-directors">
          {members.map((member) => (
            <li key={member.username} className={query && fold(`${member.name} ${member.username}`).includes(query) ? "hit" : ""}>
              <span className="avatar sm" aria-hidden="true">{initials(member.name)}</span>
              <span className="map-member-name"><strong>{displayName(member.name)}</strong><span className="subtle mono">{member.username}</span></span>
            </li>
          ))}
        </ul>
      ) : <p className="subtle">Nenhum diretor cadastrado. Use Nova pessoa com o perfil Diretor financeiro.</p>}
      <Link to={`/gestao/pessoas?grupo=${group.id}`} className="btn ghost sm">Pessoas e acessos</Link>
    </section>
  );
}

export default function GroupMap() {
  const toast = useToast();
  const map = useLoad(() => api("/api/gestao/mapa"), []);
  const [query, setQuery] = useState("");
  const [importing, setImporting] = useState(false);
  const [creating, setCreating] = useState(null);
  const [acting, setActing] = useState(null);
  const finish = () => {
    setCreating(null);
    map.reload();
  };
  const all = map.data ?? [];
  const board = all.find((group) => group.directorate);
  const groups = all.filter((group) => !group.directorate);
  const needle = fold(query);

  const visible = needle
    ? groups.filter((group) => fold(group.name).includes(needle) || group.members.some((member) => fold(`${member.name} ${member.username}`).includes(needle)))
    : groups;
  const people = groups.flatMap((group) => group.members);
  const leads = people.filter((member) => member.lead).length;
  const leaderless = groups.filter((group) => !group.members.some((member) => member.lead)).length;
  const unassigned = people.filter((member) => !member.clients.length).length;

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline">Administração</p>
          <h1>Mapa de grupos</h1>
          <p>Onde cada colaborador está: grupos, quem lidera, quem compõe a equipe e a carteira de cada um, sempre a partir do cadastro atual.</p>
        </div>
        <div className="row">
          <Button icon={FolderPlus} disabled={!map.data} onClick={() => setCreating("group")}>Novo grupo</Button>
          <Button icon={UserPlus} disabled={!all.length} onClick={() => setCreating("person")}>Nova pessoa</Button>
          <Button variant="primary" icon={FileUp} disabled={!map.data} onClick={() => setImporting(true)}>Importar estrutura</Button>
        </div>
      </header>

      {map.loading && !map.data ? <LoadingCard lines={6} /> : map.error ? (
        <Card><Empty title="Não foi possível carregar o mapa">{map.error.message}</Empty></Card>
      ) : groups.length === 0 ? (
        <Card><Empty title="Nenhum grupo cadastrado" action={<div className="row" style={{ justifyContent: "center" }}><Button icon={FolderPlus} onClick={() => setCreating("group")}>Criar um grupo</Button><Button variant="primary" icon={FileUp} onClick={() => setImporting(true)}>Importar estrutura</Button></div>}>Importe a composição das equipes (uma linha por grupo) ou crie grupo a grupo e cadastre cada pessoa.</Empty></Card>
      ) : (
        <>
          <div className="map-stats">
            <Metric icon={Building2} label="Grupos" value={number.format(groups.length)} />
            <Metric icon={Users} tone="info" label="Pessoas ativas" value={number.format(people.length)} hint={`${number.format(leads)} ${leads === 1 ? "líder" : "líderes"} · ${number.format(people.length - leads)} contadores`} />
            <Metric icon={Crown} tone={leaderless ? "gold" : "success"} label="Grupos sem líder" value={number.format(leaderless)} />
            <Metric icon={Briefcase} tone={unassigned ? "gold" : "success"} label="Pessoas sem carteira" value={number.format(unassigned)} />
          </div>

          <div className="input-icon map-search">
            <Search size={18} aria-hidden="true" />
            <input className="input" type="search" placeholder="Encontrar colaborador ou grupo" value={query} onChange={(event) => setQuery(event.target.value)} aria-label="Encontrar colaborador ou grupo" />
          </div>

          {board && (!needle || board.members.some((member) => fold(`${member.name} ${member.username}`).includes(needle))) && <Directorate group={board} query={needle} />}

          {visible.length ? (
            <div className="map-board enter">
              {visible.map((group) => <GroupColumn key={group.id} group={group} index={groups.indexOf(group)} query={needle}
                onAction={(kind, member) => setActing({ kind, group, member })} />)}
            </div>
          ) : <Card><Empty title="Ninguém corresponde à busca">Tente parte do nome ou o login.</Empty></Card>}
        </>
      )}

      {acting?.kind === "edit" && <EditGroup group={acting.group} index={groups.indexOf(acting.group)} onClose={() => setActing(null)} onDone={() => { setActing(null); map.reload(); }} />}
      {acting?.kind === "move" && (
        <MoveMember group={acting.group} groups={all} person={acting.member} onClose={() => setActing(null)} onDone={() => { setActing(null); map.reload(); }} />
      )}
      {acting?.kind === "transfer" && (
        <TransferPortfolio group={acting.group} person={acting.member} onClose={() => setActing(null)} onDone={() => { setActing(null); map.reload(); }} />
      )}
      {creating === "group" && <NewGroup onClose={() => setCreating(null)} onDone={finish} />}
      {creating === "person" && <NewPerson groups={all} onClose={() => setCreating(null)} onDone={finish} />}
      {importing && map.data && (
        <ImportDialog map={map.data} onClose={() => setImporting(false)} onDone={() => { map.reload(); toast("Mapa atualizado."); }} />
      )}
    </div>
  );
}
