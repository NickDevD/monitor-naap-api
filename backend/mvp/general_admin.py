from typing import Annotated, Literal, Union
from uuid import UUID

import psycopg
from fastapi import APIRouter, HTTPException, Query, Request, Response
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from . import accounts, auth, validation

router = APIRouter(prefix="/api/gestao")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
IBGE = Annotated[str, StringConstraints(pattern=r"^[0-9]{7}$")]
CNPJ = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9]{12}[0-9]{2}$")]
# Perfil da conta no grupo (migração 0029): contador, contador-líder ou diretor financeiro.
Role = Literal["accountant", "team-lead", "finance-director"]
PROFILE_OF_ROLE = {"accountant": "contador", "team-lead": "lider", "finance-director": "diretor-financeiro"}


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateGroup(Change):
    operation: Literal["create-group"]
    name: Name


class GroupChange(Change):
    group_id: UUID


class NamedUser(Change):
    username: str = Field(min_length=3, max_length=64)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, username: str) -> str:
        username = username.strip().lower()
        if not accounts.USERNAME_PATTERN.fullmatch(username):
            raise ValueError("Informe um usuário com letras ASCII, números, ponto, hífen ou sublinhado.")
        return username


class UserChange(GroupChange, NamedUser):
    pass


class CreateAccount(UserChange):
    operation: Literal["create-account"]
    name: Name
    password: str = Field(min_length=8, max_length=128)
    role: Role = "accountant"
    change_on_login: bool = True


class SetRole(UserChange):
    operation: Literal["set-role"]
    role: Role
    # Obrigatório para tirar alguém da diretoria: o grupo para onde a pessoa volta.
    destination_group_id: UUID | None = None


class SetJobTitle(UserChange):
    operation: Literal["set-job-title"]
    job_title: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] = ""


class SetPassword(UserChange):
    operation: Literal["set-password"]
    password: str | None = Field(default=None, min_length=8, max_length=128)
    change_on_login: bool = True


class CreateAdministrator(NamedUser):
    operation: Literal["create-administrator"]
    name: Name
    password: str = Field(min_length=8, max_length=128)
    # Igual ao cadastro de contador e líder: por padrão a senha inicial é provisória.
    change_on_login: bool = True


class SetAdministratorPassword(NamedUser):
    operation: Literal["set-administrator-password"]
    password: str | None = Field(default=None, min_length=8, max_length=128)
    change_on_login: bool = True


class RevokeAdministrator(NamedUser):
    operation: Literal["revoke-administrator"]


class CreateMunicipality(GroupChange):
    operation: Literal["create-municipality"]
    name: Name
    ibge: IBGE


class CreateEntity(GroupChange):
    operation: Literal["create-entity"]
    name: Name
    ibge: IBGE
    cnpj: CNPJ


class Assign(UserChange):
    operation: Literal["assign"]
    ibge: IBGE
    cnpj: CNPJ | None


class Revoke(GroupChange):
    operation: Literal["revoke"]
    assignment_id: UUID


class DisableAccount(UserChange):
    operation: Literal["disable-account"]


class DeleteAccount(UserChange):
    operation: Literal["delete-account"]
    admin_password: str = Field(min_length=1, max_length=128)


class ClientChange(GroupChange):
    ibge: IBGE
    cnpj: CNPJ | None = None


class ArchiveClient(ClientChange):
    operation: Literal["archive-client"]


class RestoreClient(ClientChange):
    operation: Literal["restore-client"]


class DeleteClient(ClientChange):
    operation: Literal["delete-client"]
    confirm_name: str = Field(min_length=1, max_length=140)
    admin_password: str = Field(min_length=1, max_length=128)


class RenameGroup(GroupChange):
    operation: Literal["rename-group"]
    name: Name


class SetGroupColor(GroupChange):
    # Cor fixa do grupo nas telas (migração 0049): uma das 8 cores da paleta.
    operation: Literal["set-group-color"]
    color: Annotated[int, Field(ge=1, le=8)]


class DeleteGroup(GroupChange):
    operation: Literal["delete-group"]
    confirm_name: str = Field(min_length=1, max_length=140)


class TransferPortfolio(UserChange):
    # Passa a carteira (atribuições ativas) de `username` para `to_username`, no mesmo grupo.
    operation: Literal["transfer-portfolio"]
    to_username: str = Field(min_length=3, max_length=64)
    assignment_ids: list[UUID] | None = Field(default=None, max_length=500)


class MoveMember(UserChange):
    # Leva `username` para outro grupo; a carteira fica no grupo atual, com `successor` ou sem responsável.
    operation: Literal["move-member"]
    destination_group_id: UUID
    successor: str | None = Field(default=None, min_length=3, max_length=64)
    lead: bool = False


GROUP_OPERATIONS = (RenameGroup, SetGroupColor, DeleteGroup, TransferPortfolio, MoveMember)


ManagementChange = Annotated[
    Union[CreateGroup, CreateAccount, SetRole, SetJobTitle, SetPassword, CreateMunicipality, CreateEntity, Assign, Revoke,
          DisableAccount, DeleteAccount, ArchiveClient, RestoreClient, DeleteClient, RenameGroup, SetGroupColor, DeleteGroup,
          TransferPortfolio, MoveMember],
    Field(discriminator="operation"),
]
AdministratorChange = Annotated[Union[CreateAdministrator, RevokeAdministrator, SetAdministratorPassword],
                                Field(discriminator="operation")]


def session_digest(request: Request, *, required: bool = False) -> str:
    digest = auth.read_token(request, auth.GENERAL_COOKIE)
    if not digest and auth.read_token(request):
        raise HTTPException(403, "A conta atual não tem acesso à Gestão.")
    if not digest:
        raise HTTPException(401, "Entre com a conta de administrador geral.")
    auth.require_browser_session(request, auth.Session(digest, general=True), required=required)
    return digest


def validate_write_origin(request):
    # Origem local/SSH ou, com Cloudflare Access validado, o endereço do túnel.
    auth.require_origin(request, required=True)


def hash_initial_password(db, digest, password):
    authorized = db.execute("SELECT naap_auth.general_admin_profile(%s)", (digest,)).fetchone()[0]
    if not authorized:
        raise HTTPException(403, "A sessão não permite esta operação.")
    if not auth.login_lock.acquire(blocking=False):
        raise HTTPException(429, "Aguarde um momento antes de cadastrar novamente.")
    try:
        return accounts.hash_password(password)
    finally:
        auth.login_lock.release()


def confirm_admin_password(db, digest, password):
    # Exclusão é irreversível: a senha do próprio administrador confirma a intenção.
    row = db.execute("SELECT * FROM naap_auth.general_admin_own_credential(%s)", (digest,)).fetchone()
    if not row:
        raise HTTPException(403, "A sessão não permite esta operação.")
    username, stored = row
    if not auth.login_lock.acquire(blocking=False):
        raise HTTPException(429, "Aguarde um momento e tente novamente.")
    try:
        now = auth.monotonic()
        first_failure, failures = auth.failed_attempts.get(username, (now, 0))
        if failures >= 5 and first_failure > now - 60:
            raise HTTPException(429, "Muitas tentativas. Aguarde um minuto.")
        if not accounts.verify_password(password, stored):
            auth.failed_attempts[username] = (first_failure if failures else now, failures + 1)
            raise HTTPException(403, "Senha de administrador incorreta.")
        auth.failed_attempts.pop(username, None)
    finally:
        auth.login_lock.release()


@router.get("")
def directory(request: Request, group_id: UUID | None = None):
    digest = session_digest(request)
    try:
        with accounts.connect_general_admin() as db:
            return db.execute("SELECT naap_auth.general_admin_directory(%s, %s)", (digest, group_id)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão ou o grupo não permite esta operação.") from exc


CLIENT_STATE_MESSAGES = {
    "Client archived": "Este cliente está arquivado. Reative-o antes de usá-lo de novo.",
    "Municipality archived": "O município desta entidade está arquivado. Reative o município primeiro.",
    "Client status unchanged": "O cliente já está nessa situação. Atualize a página.",
    "Archive the client before deleting it": "Arquive o cliente antes de excluí-lo.",
    "Choose the destination group": "Escolha o grupo para onde a pessoa vai ao sair da diretoria.",
    "The directorate has no clients": "Os clientes da Diretoria são escolhidos pelo próprio diretor, em Minha carteira. Escolha um grupo de trabalho.",
    "Directorate holds only finance directors": "Na Diretoria ficam só diretores. Cadastre a pessoa em um grupo ou com o perfil de diretor financeiro.",
    "The directorate is not a work group": "A Diretoria não é um grupo de trabalho: quem entra ou sai dela muda pelo perfil de diretor.",
    "Group not empty": "O grupo ainda tem pessoas (inclusive desativadas), clientes (inclusive arquivados) ou documentos. Mova ou exclua o que resta antes de excluir o grupo.",
    "Same group": "A pessoa já está nesse grupo.",
    "Choose an active colleague in the same group": "Escolha uma pessoa ativa do mesmo grupo para assumir a carteira.",
    "Nothing to transfer": "Essa pessoa não tem carteira ativa para transferir.",
}


def state_conflict(exc: psycopg.Error) -> HTTPException:
    message = exc.diag.message_primary or ""
    return HTTPException(409, CLIENT_STATE_MESSAGES.get(message, "Desative a conta antes de excluí-la."))


def group_change(db, digest, command):
    # Editar grupo, mover pessoa de grupo e transferir carteira (migração 0046).
    try:
        if isinstance(command, RenameGroup):
            db.execute("SELECT naap_auth.general_admin_rename_group(%s, %s, %s)", (digest, command.group_id, command.name))
        elif isinstance(command, SetGroupColor):
            db.execute("SELECT naap_auth.general_admin_set_group_color(%s, %s, %s)", (digest, command.group_id, command.color))
        elif isinstance(command, DeleteGroup):
            db.execute("SELECT naap_auth.general_admin_delete_group(%s, %s, %s)",
                       (digest, command.group_id, command.confirm_name))
        elif isinstance(command, TransferPortfolio):
            db.execute("SELECT naap_auth.general_admin_transfer_portfolio(%s, %s, %s, %s, %s)",
                       (digest, command.group_id, command.username, command.to_username.strip().lower(),
                        command.assignment_ids))
        else:
            db.execute("SELECT naap_auth.general_admin_move_member(%s, %s, %s, %s, %s, %s)",
                       (digest, command.group_id, command.username, command.destination_group_id,
                        command.successor.strip().lower() if command.successor else None, command.lead))
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(409, "Já existe um grupo com esse nome.") from exc
    except psycopg.errors.InvalidParameterValue as exc:
        message = "O nome digitado não confere com o nome do grupo." if isinstance(command, DeleteGroup) else "Informe um nome de grupo válido."
        raise HTTPException(422, message) from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "Pessoa ou grupo não encontrado. Atualize a página.") from exc


def client_change(db, digest, command):
    # Arquivar e reativar são reversíveis; excluir exige cliente arquivado, nome digitado e senha do administrador.
    try:
        if isinstance(command, DeleteClient):
            confirm_admin_password(db, digest, command.admin_password)
            db.execute("SELECT naap_auth.general_admin_delete_client(%s, %s, %s, %s, %s)",
                       (digest, command.group_id, command.ibge, command.cnpj, command.confirm_name))
        else:
            db.execute("SELECT naap_auth.general_admin_client_status(%s, %s, %s, %s, %s)",
                       (digest, command.group_id, command.ibge, command.cnpj, isinstance(command, ArchiveClient)))
    except psycopg.errors.InvalidParameterValue as exc:
        raise HTTPException(422, "O nome digitado não confere com o cadastro do cliente.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "Cliente não encontrado neste grupo. Atualize a página.") from exc


@router.get("/clientes/impacto")
def client_impact(request: Request, group_id: UUID, ibge: Annotated[str, Query(pattern=r"^[0-9]{7}$")],
                  cnpj: Annotated[str | None, Query(pattern=r"^[A-Z0-9]{12}[0-9]{2}$")] = None):
    digest = session_digest(request)
    try:
        with accounts.connect_general_admin() as db:
            return db.execute("SELECT naap_auth.general_admin_client_impact(%s, %s, %s, %s)",
                              (digest, group_id, ibge, cnpj)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão ou o grupo não permite esta operação.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "Cliente não encontrado neste grupo. Atualize a página.") from exc


@router.get("/mapa")
def group_map(request: Request):
    digest = session_digest(request)
    try:
        with accounts.connect_general_admin() as db:
            return db.execute("SELECT naap_auth.general_admin_group_map(%s)", (digest,)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão não permite esta operação.") from exc


@router.post("", status_code=204)
def change(command: ManagementChange, request: Request):
    validate_write_origin(request)
    digest = session_digest(request, required=isinstance(command, (SetRole, SetJobTitle, SetPassword, DeleteAccount, DeleteClient, DeleteGroup, TransferPortfolio, MoveMember)) or
                            isinstance(command, CreateAccount) and command.role != "accountant")
    data = command.model_dump(mode="json", exclude={"operation", "password", "role", "admin_password", "change_on_login",
                                                    "confirm_name"})
    if isinstance(command, CreateMunicipality):
        data["name"] = validation.municipality(command.ibge)[0]
    elif isinstance(command, CreateEntity):
        validation.verify_entity(command.cnpj, command.ibge)
    try:
        with accounts.connect_general_admin() as db:
            if isinstance(command, CreateGroup) and db.execute(
                    "SELECT naap_auth.general_admin_group_name_taken(%s, %s)", (digest, command.name)).fetchone()[0]:
                raise HTTPException(409, "Já existe um grupo com esse nome.")
            if isinstance(command, GROUP_OPERATIONS):
                group_change(db, digest, command)
                return Response(status_code=204)
            if isinstance(command, (ArchiveClient, RestoreClient, DeleteClient)):
                client_change(db, digest, command)
                return Response(status_code=204)
            if isinstance(command, DeleteAccount):
                confirm_admin_password(db, digest, command.admin_password)
                db.execute("SELECT naap_auth.general_admin_delete_account(%s, %s, %s)",
                           (digest, command.group_id, command.username))
                return Response(status_code=204)
            if isinstance(command, SetJobTitle):
                if len(command.job_title) == 1:
                    raise HTTPException(422, "Informe o cargo com pelo menos 2 letras ou deixe em branco.")
                db.execute("SELECT naap_auth.general_admin_set_job_title(%s, %s, %s, %s)",
                           (digest, command.group_id, command.username, command.job_title))
                return Response(status_code=204)
            if isinstance(command, SetPassword):
                stored = hash_initial_password(db, digest, command.password) if command.password else None
                db.execute("SELECT naap_auth.general_admin_set_password(%s, %s, %s, %s, %s)",
                           (digest, command.group_id, command.username, stored, command.change_on_login))
                return Response(status_code=204)
            if isinstance(command, CreateAccount):
                data["password_hash"] = hash_initial_password(db, digest, command.password)
            if not isinstance(command, SetRole):
                db.execute("SELECT naap_auth.general_admin_change(%s, %s, %s)",
                           (digest, command.operation, Jsonb(data)))
            if isinstance(command, CreateAccount) and command.change_on_login:
                # A administração escolhe se a senha inicial é provisória (troca obrigatória no primeiro acesso).
                db.execute("SELECT naap_auth.general_admin_require_password_change(%s, %s, %s)",
                           (digest, command.group_id, command.username))
            if isinstance(command, SetRole) or isinstance(command, CreateAccount) and command.role != "accountant":
                db.execute("SELECT naap_auth.general_admin_set_profile(%s, %s, %s, %s, %s)",
                           (digest, command.group_id, command.username, PROFILE_OF_ROLE[command.role],
                            getattr(command, "destination_group_id", None)))
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão ou o grupo não permite esta operação.") from exc
    except psycopg.errors.ObjectNotInPrerequisiteState as exc:
        raise state_conflict(exc) from exc
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(409, "Já existe um registro com esses dados.") from exc
    except (psycopg.errors.ForeignKeyViolation, psycopg.errors.NoDataFound) as exc:
        raise HTTPException(409, "A conta, o município, a entidade ou a atribuição não está disponível neste grupo.") from exc
    return Response(status_code=204)


@router.get("/administradores")
def administrators(request: Request):
    digest = session_digest(request, required=True)
    try:
        with accounts.connect_general_admin() as db:
            return db.execute("SELECT naap_auth.general_admin_accounts(%s)", (digest,)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão não permite esta operação.") from exc


@router.post("/administradores", status_code=204)
def change_administrator(command: AdministratorChange, request: Request):
    validate_write_origin(request)
    digest = session_digest(request, required=True)
    data = command.model_dump(exclude={"operation", "password"})
    try:
        with accounts.connect_general_admin() as db:
            if isinstance(command, (CreateAdministrator, SetAdministratorPassword)) and command.password:
                data["password_hash"] = hash_initial_password(db, digest, command.password)
            db.execute("SELECT naap_auth.general_admin_account_change(%s, %s, %s)",
                       (digest, command.operation, Jsonb(data)))
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão não permite esta operação.") from exc
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(409, "Este usuário já está cadastrado.") from exc
    except psycopg.errors.CheckViolation as exc:
        if isinstance(command, SetAdministratorPassword):
            raise HTTPException(409, "Troque a sua própria senha em Meu perfil.") from exc
        raise HTTPException(409, "Outro administrador ativo precisa revogar esta conta.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(409, "A conta de administração já está indisponível.") from exc
    return Response(status_code=204)


class ArchivedNoticeChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["restore", "delete", "delete-all"]
    notice_id: UUID | None = None


@router.get("/avisos-arquivados")
def archived_notices(request: Request):
    digest = session_digest(request, required=True)
    try:
        with accounts.connect_general_admin() as db:
            return db.execute("SELECT naap_auth.general_admin_archived_notices(%s)", (digest,)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão não permite esta operação.") from exc


@router.post("/avisos-arquivados")
def change_archived_notice(command: ArchivedNoticeChange, request: Request):
    validate_write_origin(request)
    digest = session_digest(request, required=True)
    if command.operation != "delete-all" and command.notice_id is None:
        raise HTTPException(422, "Informe o aviso.")
    try:
        with accounts.connect_general_admin() as db:
            count = db.execute("SELECT naap_auth.general_admin_archived_notice_change(%s, %s, %s)",
                               (digest, command.operation, command.notice_id)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege as exc:
        raise HTTPException(403, "A sessão não permite esta operação.") from exc
    except psycopg.errors.NoDataFound as exc:
        raise HTTPException(404, "Este aviso não está mais entre os arquivados. Atualize a página.") from exc
    return {"count": count}
