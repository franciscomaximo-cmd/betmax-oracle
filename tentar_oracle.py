"""Tenta criar uma máquina Always Free da Oracle a partir de uma stack do Resource Manager.

Uma tentativa por execução (o workflow é lançado de fora, por workflow_dispatch):
- só faz apply da stack do segredo OCI_STACK_ID (nome, compartimento e região confirmados antes);
- a máquina já existe (criada.json, ou instância ativa com o nome da stack) ou o apply dá certo: o IP público vai
  só por Telegram para o chat privado; nunca fica no registo nem nos registos das execuções;
- "Out of host capacity" e erros transitórios: ficam no registo e tenta-se na execução seguinte;
- outro erro do apply: regista, avisa o chat privado e marca parado.json (as execuções seguintes não fazem nada);
- um job da stack ainda a correr: não lança outro;
- a partir de 24/12/2026 deixa de tentar e avisa uma única vez (prazo.json);
- erro inesperado do script: regista e avisa uma vez por tipo de erro (ultimo_erro.json, limpo quando uma
  tentativa volta a chegar ao "sem capacidade" ou ao sucesso);
- 429 TooManyRequests da Oracle: pausa (pausa.json, pausa_ate) de 25 min, que duplica a cada 429 seguido (até 4 h);
  durante a pausa só regista "em pausa (429)" e não chama a Oracle. 429 e TransientServiceError não avisam, a não
  ser ao 6.º seguido sem nenhuma tentativa válida (um aviso só). Tudo volta ao normal no primeiro "sem capacidade".

O repositório é público: tudo o que vai para o registo e para a consola passa por `limpar` (sem OCIDs, IPs nem
impressões digitais de chaves). Nunca mostra a chave, a configuração, o token nem o ID do chat.

Uso: python tentar_oracle.py [pasta]     (por omissão "registo": o ramo `registo` no workflow)
"""

import json
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

NOME = "betmax-pinnfeed"
REGIAO = "eu-madrid-1"
PRAZO = date(2026, 12, 24)
SEM_CAPACIDADE = "out of host capacity"
TRANSITORIOS = ("toomanyrequests", "429", "internalerror", "timeout", "timed out", "temporarily")
A_CORRER = ("ACCEPTED", "IN_PROGRESS", "CANCELING")
ESPERA_APPLY_S = 420  # o workflow tem 10 min; um apply que demore mais fica para a execução seguinte ver
MSG_CRIADA = "✅ Máquina Oracle criada: {ip}"
MSG_PRAZO = "⏹️ Prazo Oracle terminado sem capacidade."
MARCAS = ("criada.json", "parado.json", "prazo.json")
PAUSA = "pausa.json"
PAUSA_MIN, PAUSA_MAX = 25, 240  # minutos: 25 (salta só uma execução de 15 em 15) → 50 → 100 → 200 → 240 (4 h)
FALHAS_AVISO = 6  # 429/TransientServiceError seguidos sem tentativa válida antes de um aviso
MSG_FALHAS = ("⚠️ Oracle: {n} falhas transitórias seguidas (429 ou TransientServiceError) sem nenhuma tentativa "
              "válida. Continuo a tentar com pausas.")

_SENSIVEL = [
    (re.compile(r"ocid1\.[A-Za-z0-9._-]+"), "<ocid>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
    (re.compile(r"\b[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){15}\b"), "<fingerprint>"),
]


def limpar(texto: str) -> str:
    """Tira OCIDs, IPs e impressões digitais de chaves (o registo e a consola são públicos)."""
    for padrao, troca in _SENSIVEL:
        texto = padrao.sub(troca, texto)
    return texto


def registar(pasta: Path, texto: str, agora: datetime) -> None:
    linha = limpar(f"{agora:%Y-%m-%d %H:%M:%S} UTC | {texto}")
    print(linha)
    pasta.mkdir(parents=True, exist_ok=True)
    with (pasta / "tentativas.log").open("a", encoding="utf-8") as f:
        f.write(linha + "\n")


def marcar(pasta: Path, nome: str, agora: datetime, **dados) -> None:
    (pasta / nome).write_text(json.dumps({"quando": agora.isoformat(), **dados}, ensure_ascii=False), encoding="utf-8")


def transitorio(erro: str) -> bool:
    return any(t in erro.lower() for t in TRANSITORIOS)


def ler_pausa(pasta: Path) -> dict:
    f = pasta / PAUSA
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}


def em_pausa(pasta: Path, agora: datetime) -> str:
    """A hora até à qual não se chama a Oracle ("" se não houver pausa ou já tiver passado)."""
    ate = ler_pausa(pasta).get("pausa_ate", "")
    return ate if ate and datetime.fromisoformat(ate) > agora else ""


def falha_transitoria(pasta: Path, agora: datetime, e429: bool, texto: str, enviar) -> str:
    """429 ou TransientServiceError: conta as seguidas, pausa (só no 429) e um aviso único ao 6.º seguido."""
    p = ler_pausa(pasta)
    p["seguidas"] = p.get("seguidas", 0) + 1
    if e429:
        p["minutos"] = min(p["minutos"] * 2, PAUSA_MAX) if p.get("minutos") else PAUSA_MIN
        p["pausa_ate"] = (agora + timedelta(minutes=p["minutos"])).isoformat()
        texto += f"; pausa de {p['minutos']} min (até {agora + timedelta(minutes=p['minutos']):%H:%M} UTC)"
    registar(pasta, texto, agora)
    avisa = p["seguidas"] >= FALHAS_AVISO and not p.get("avisado")
    p["avisado"] = p.get("avisado") or avisa
    (pasta / PAUSA).write_text(json.dumps(p), encoding="utf-8")
    if avisa:
        avisar(pasta, MSG_FALHAS.format(n=p["seguidas"]), agora, enviar)
    return "429" if e429 else "transitório"


def normal(pasta: Path) -> None:
    """Uma tentativa válida: acaba a pausa, a contagem de falhas e o aviso (que fica pronto para voltar a sair)."""
    (pasta / PAUSA).unlink(missing_ok=True)


def telegram_admin(texto: str, env=os.environ) -> None:
    """Só para o TELEGRAM_CHAT_ADMIN, que tem de ser um chat privado (ID positivo; os grupos são negativos)."""
    token, admin = env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ADMIN", "")
    if not token or not admin.isdigit():
        raise RuntimeError("TELEGRAM_CHAT_ADMIN em falta ou não é um chat privado: nada enviado")
    corpo = json.dumps({"chat_id": admin, "text": texto}).encode()
    try:
        with urlopen(Request(f"https://api.telegram.org/bot{token}/sendMessage", data=corpo,
                             headers={"Content-Type": "application/json"}), timeout=20) as r:
            ok = json.loads(r.read()).get("ok")
    except Exception as e:  # a mensagem do erro nunca leva o URL (com o token)
        raise RuntimeError(f"Telegram falhou ({type(e).__name__})") from None
    if not ok:
        raise RuntimeError("Telegram recusou a mensagem")


def avisar(pasta: Path, texto: str, agora: datetime, enviar) -> None:
    try:
        enviar(texto)
        registar(pasta, "mensagem enviada ao chat privado", agora)
    except RuntimeError as e:
        registar(pasta, f"mensagem NÃO enviada: {e}", agora)


def tentar(oracle, pasta: Path, agora: datetime, enviar=telegram_admin) -> str:
    """Uma tentativa. `oracle` é o acesso à conta (Oracle abaixo; nos testes, um falso). Devolve o que aconteceu."""
    if (pasta / "criada.json").exists():
        return "já criada: nada a fazer"
    if (pasta / "parado.json").exists():
        return "parado: nada a fazer"
    if (pasta / "prazo.json").exists():
        return "prazo terminado: nada a fazer"
    if agora.date() >= PRAZO:
        registar(pasta, "prazo de 24/12/2026 terminado sem capacidade: deixo de tentar", agora)
        marcar(pasta, "prazo.json", agora)
        avisar(pasta, MSG_PRAZO, agora, enviar)
        return "prazo"
    ate = em_pausa(pasta, agora)
    if ate:
        registar(pasta, f"em pausa (429) até {datetime.fromisoformat(ate):%H:%M} UTC", agora)
        return "em pausa"
    if not oracle.stack_certa():
        registar(pasta, "a stack não é a esperada (nome, compartimento ou região): nada feito", agora)
        marcar(pasta, "parado.json", agora, motivo="stack inesperada")
        avisar(pasta, "⚠️ Oracle: a stack não é a esperada; as tentativas pararam sem fazer nada.", agora, enviar)
        return "parado"
    ip = oracle.ip_instancia()
    if ip:
        return criada(pasta, ip, "a instância já existe", agora, enviar)
    if oracle.job_a_correr():
        registar(pasta, "job anterior ainda a correr", agora)
        return "job a correr"
    estado, erro = oracle.apply()
    if estado == "SUCCEEDED":
        return criada(pasta, oracle.ip_instancia() or "por confirmar", "apply SUCCEEDED", agora, enviar)
    if estado in A_CORRER:
        registar(pasta, f"apply ainda {estado} ao fim de {ESPERA_APPLY_S // 60} min: vejo na execução seguinte", agora)
        return "job a correr"
    if SEM_CAPACIDADE in erro.lower():
        registar(pasta, f"sem capacidade ({erro[:120]})", agora)
        (pasta / "ultimo_erro.json").unlink(missing_ok=True)  # o script voltou a funcionar: o próximo erro volta a avisar
        normal(pasta)
        return "sem capacidade"
    if transitorio(erro):
        e429 = "429" in erro or "toomanyrequests" in erro.lower()
        return falha_transitoria(pasta, agora, e429, f"erro transitório ({erro[:200]})", enviar)
    registar(pasta, f"erro que não é de capacidade: {erro[:300]}", agora)
    marcar(pasta, "parado.json", agora, motivo=limpar(erro[:300]))
    avisar(pasta, "⚠️ Oracle: o apply falhou com um erro que não é de capacidade; as tentativas pararam.\n"
                  f"{erro[:300]}", agora, enviar)
    return "parado"


def criada(pasta: Path, ip: str, texto: str, agora: datetime, enviar) -> str:
    # O IP só vai por Telegram: o registo, criada.json e a consola são públicos
    registar(pasta, f"{texto}: máquina criada (IP enviado só por Telegram)", agora)
    marcar(pasta, "criada.json", agora)
    (pasta / "ultimo_erro.json").unlink(missing_ok=True)
    normal(pasta)
    avisar(pasta, MSG_CRIADA.format(ip=ip), agora, enviar)
    return "criada"


def erro_do_script(pasta: Path, e: Exception, agora: datetime, enviar) -> None:
    """Regista o erro e avisa uma única vez por tipo (só o nome do tipo: sem segredos nem stack trace)."""
    tipo = type(e).__name__
    registar(pasta, f"erro transitório do script: {tipo}: {str(e)[:300]}", agora)
    ultimo = pasta / "ultimo_erro.json"
    if ultimo.exists() and json.loads(ultimo.read_text(encoding="utf-8")).get("tipo") == tipo:
        return
    marcar(pasta, "ultimo_erro.json", agora, tipo=tipo)
    avisar(pasta, f"⚠️ Tentativa Oracle falhou: {tipo}", agora, enviar)


class Oracle:
    """Acesso à conta pelo SDK `oci`. A chave vai para um ficheiro temporário (600), apagado em fechar()."""

    def __init__(self, env=os.environ):
        import oci  # só aqui: os testes não precisam do SDK

        self.oci = oci
        self.stack_id = env["OCI_STACK_ID"]
        fd, self.chave = tempfile.mkstemp(suffix=".pem")
        try:
            os.chmod(self.chave, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(env["OCI_KEY"].strip() + "\n")
            config = {"user": env["OCI_USER"], "fingerprint": env["OCI_FINGERPRINT"], "tenancy": env["OCI_TENANCY"],
                      "region": env["OCI_REGION"], "key_file": self.chave}
            oci.config.validate_config(config)
        except BaseException:
            self.fechar()
            raise
        self.tenancy, self.regiao = config["tenancy"], config["region"]
        self.rm = oci.resource_manager.ResourceManagerClient(config)
        self.compute = oci.core.ComputeClient(config)
        self.rede = oci.core.VirtualNetworkClient(config)

    def fechar(self) -> None:
        try:
            os.remove(self.chave)
        except OSError:
            pass

    def stack_certa(self) -> bool:
        s = self.rm.get_stack(self.stack_id).data
        return (self.regiao == REGIAO and s.display_name == NOME and s.compartment_id == self.tenancy
                and f".{REGIAO}." in s.id)

    def ip_instancia(self) -> str:
        """IP público da instância ativa com o nome da stack ("" se não houver nenhuma)."""
        lista = self.oci.pagination.list_call_get_all_results(
            self.compute.list_instances, self.tenancy, display_name=NOME).data
        ativa = next((i for i in lista if i.lifecycle_state not in ("TERMINATED", "TERMINATING")), None)
        if not ativa:
            return ""
        for a in self.compute.list_vnic_attachments(self.tenancy, instance_id=ativa.id).data:
            ip = self.rede.get_vnic(a.vnic_id).data.public_ip
            if ip:
                return ip
        return f"sem IP público ({ativa.lifecycle_state})"

    def job_a_correr(self) -> bool:
        jobs = self.rm.list_jobs(stack_id=self.stack_id, sort_by="TIMECREATED", sort_order="DESC", limit=5).data
        return any(j.lifecycle_state in A_CORRER for j in jobs)

    def apply(self) -> tuple[str, str]:
        """Lança o apply (aprovação automática) e segue-o. Devolve (estado final, 1.ª linha "Error" dos logs)."""
        m = self.oci.resource_manager.models
        job = self.rm.create_job(m.CreateJobDetails(
            stack_id=self.stack_id, job_operation_details=m.CreateApplyJobOperationDetails(
                execution_plan_strategy="AUTO_APPROVED"))).data
        fim = time.monotonic() + ESPERA_APPLY_S
        while job.lifecycle_state in A_CORRER and time.monotonic() < fim:
            time.sleep(10)
            job = self.rm.get_job(job.id).data
        if job.lifecycle_state in A_CORRER or job.lifecycle_state == "SUCCEEDED":
            return job.lifecycle_state, ""
        logs = self.oci.pagination.list_call_get_all_results(self.rm.get_job_logs, job.id).data
        linhas = [(l.message or "").strip() for l in logs]
        return job.lifecycle_state, next((l for l in linhas if l.startswith("Error")), job.lifecycle_state)


def main(argumentos: list[str], enviar=telegram_admin) -> int:
    pasta = Path(argumentos[0]) if argumentos else Path("registo")
    agora = datetime.now(timezone.utc)
    oracle = None
    try:
        # Sem SDK nem segredos se já não há nada a fazer (máquina criada, parado, prazo) ou se está em pausa
        if any((pasta / n).exists() for n in MARCAS) or agora.date() >= PRAZO or em_pausa(pasta, agora):
            print(tentar(None, pasta, agora, enviar))
            return 0
        oracle = Oracle()
        print(tentar(oracle, pasta, agora, enviar))
    except Exception as e:  # nunca fica em silêncio: registo e tenta-se na execução seguinte
        e429 = getattr(e, "status", None) == 429
        if e429 or type(e).__name__ == "TransientServiceError":  # 10/12: 429 em todos os create_job de 5 em 5 min
            falha_transitoria(pasta, agora, e429, f"erro transitório da Oracle: {type(e).__name__} "
                                                  f"{getattr(e, 'status', '')} {getattr(e, 'code', '')}".rstrip(), enviar)
        else:
            erro_do_script(pasta, e, agora, enviar)  # os inesperados avisam uma vez por tipo, como antes
    finally:
        if oracle:
            oracle.fechar()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
