import { ArrowLeft, ArrowRight, BadgeCheck, CalendarRange, FileSearch, FileSpreadsheet, FileText, Percent, Scale, TrendingUp, GitCompareArrows } from "lucide-react";
import { api } from "../api.js";
import { useProfile } from "../App.jsx";
import { Link, useRouter } from "../router.jsx";
import { Badge, Card, Empty, LoadingCard, useLoad, useToast } from "../components/ui.jsx";
import { IndicesConstitucionais, LimitesDispensa, PrazosLicitacao, ReajusteContratual, ValidadorCnpj } from "../tools/calculators.jsx";

export const TOOL_LIST = [
  { key: "analise-balancos", name: "Análise de balanços com IA", icon: FileSpreadsheet, summary: "Lê ou recebe BO, BF, BP, DVP e DFC, calcula indicadores e confere os quadros entre si.", href: "/balancos", members: true },
  { key: "notas-explicativas", name: "Notas explicativas", icon: FileText, summary: "Ficha da entidade, modelos do setor público, campos vinculados aos valores e exportação para o Word.", href: "/notas", members: true },
  { key: "conciliacao-reinf", name: "Conciliação Reinf", icon: GitCompareArrows, summary: "Confere os eventos R-4010 com o relatório de empenhos pagos e mostra só o que diverge.", href: "/reinf", members: true },
  { key: "consulta-pncp", name: "Consulta ao PNCP", icon: FileSearch, summary: "Licitações publicadas por período, modalidade, UF ou CNPJ.", href: "/licitacoes" },
  { key: "prazos-licitacao", name: "Prazos de propostas", icon: CalendarRange, summary: "Data mínima de abertura pela Lei 14.133, art. 55, em dias úteis.", component: PrazosLicitacao },
  { key: "limites-dispensa", name: "Limites de dispensa", icon: Scale, summary: "Saldo do exercício frente aos limites do art. 75 atualizados.", component: LimitesDispensa },
  { key: "indices-constitucionais", name: "Índices constitucionais", icon: Percent, summary: "Educação 25%, saúde 15%, Fundeb 70% e pessoal pela LRF.", component: IndicesConstitucionais },
  { key: "validador-cnpj", name: "Validador de CNPJ", icon: BadgeCheck, summary: "Confere dígitos de listas inteiras, inclusive o CNPJ alfanumérico.", component: ValidadorCnpj },
  { key: "reajuste-contratual", name: "Reajuste contratual", icon: TrendingUp, summary: "Índice acumulado, novo valor e data de aniversário do contrato.", component: ReajusteContratual },
];

function ToolPage({ tool, enabled }) {
  const Component = tool.component;
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <Link to="/ferramentas" className="btn ghost sm" style={{ marginLeft: -12, marginBottom: 8 }}><ArrowLeft size={16} aria-hidden="true" /> Ferramentas</Link>
          <h1>{tool.name}</h1>
          <p>{tool.summary}</p>
        </div>
      </header>
      {enabled ? <Component /> : <Card><Empty title="Ferramenta indisponível">Esta ferramenta está desligada ou não foi liberada para o seu perfil. Peça à administração.</Empty></Card>}
      <p className="subtle" style={{ fontSize: 13 }}>Resultado de apoio. Confira a legislação municipal e as orientações do tribunal de contas do estado antes de decidir.</p>
    </div>
  );
}

export default function Tools() {
  const profile = useProfile();
  const toast = useToast();
  const { path } = useRouter();
  const settings = useLoad(() => api("/api/ferramentas"));
  const admin = profile.role === "admin";
  const key = path.split("/")[2];

  if (settings.loading && !settings.data) return <LoadingCard lines={6} />;
  if (key) {
    const tool = TOOL_LIST.find((item) => item.key === key && item.component);
    if (!tool) return <Card><Empty title="Ferramenta não encontrada" action={<Link className="btn primary" to="/ferramentas">Ver ferramentas</Link>} /></Card>;
    return <ToolPage tool={tool} enabled={admin || settings.data?.[tool.key]} />;
  }

  const toggle = async (tool, enabled) => {
    try {
      await api(`/api/ferramentas/${tool.key}`, { method: "PUT", body: { enabled } });
      toast(`${tool.name} ${enabled ? "ativada" : "desativada"} para todos.`);
      settings.reload();
    } catch (failure) {
      toast(failure.message, "error");
    }
  };

  const visible = TOOL_LIST.filter((tool) => admin || settings.data?.[tool.key]);
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <p className="overline">Feitas para a contabilidade pública</p>
          <h1>Ferramentas</h1>
          <p>Cálculos e conferências da rotina, com a regra legal ao lado do resultado. {admin ? <>A chave de cada cartão liga ou desliga a ferramenta para todos. Quem usa cada uma (por perfil ou pessoa) fica em <Link to="/gestao/permissoes">Perfis e permissões</Link>.</> : ""}</p>
        </div>
      </header>
      {visible.length === 0 ? <Card><Empty title="Nenhuma ferramenta disponível">A administração ainda não liberou ferramentas para o seu perfil.</Empty></Card> : (
        <div className="grid grid-auto enter">
          {visible.map((tool) => {
            const enabled = Boolean(settings.data?.[tool.key]);
            const href = tool.href ?? `/ferramentas/${tool.key}`;
            return (
              <article key={tool.key} className="card interactive tool-card">
                <div className="spread">
                  <span className="tool-icon" aria-hidden="true"><tool.icon size={22} /></span>
                  {admin ? (
                    <label className="check" style={{ minHeight: 44 }}>
                      <span className="subtle" style={{ fontSize: 13 }}>{enabled ? "Ativa" : "Desativada"}</span>
                      <input type="checkbox" role="switch" className="switch" checked={enabled} onChange={(event) => toggle(tool, event.target.checked)} aria-label={`Disponibilizar ${tool.name}`} />
                    </label>
                  ) : <Badge tone="success" plain>Disponível</Badge>}
                </div>
                <h3>{tool.name}</h3>
                <p>{tool.summary}</p>
                {admin && tool.members
                  ? <p className="subtle" style={{ fontSize: 13 }}>Usada nas contas da equipe, com a carteira de cada um.</p>
                  : <Link to={href} className="btn secondary" style={{ justifySelf: "start", marginTop: 4 }}>Abrir <ArrowRight size={16} aria-hidden="true" /></Link>}
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
