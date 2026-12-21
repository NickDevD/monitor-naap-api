// Endereço da ficha "Pontos de atenção" a partir do link do PNCP (alertas) ou do número de controle (consultas).
// Fica fora de BidReview.jsx para o sino do menu não puxar a tela inteira para a abertura do sistema.
const PNCP_PURCHASE = /^https:\/\/pncp\.gov\.br\/app\/editais\/([A-Z0-9]{12}[0-9]{2})\/(\d{4})\/(\d{1,10})$/;
const CONTROL = /^([A-Z0-9]{12}[0-9]{2})-1-(\d{1,10})\/(\d{4})$/;

export function reviewPath(reference) {
  const link = PNCP_PURCHASE.exec(reference ?? "");
  if (link) return `/licitacoes/ficha/${link[1]}/${link[2]}/${Number(link[3])}`;
  const control = CONTROL.exec(reference ?? "");
  return control ? `/licitacoes/ficha/${control[1]}/${control[3]}/${Number(control[2])}` : null;
}
