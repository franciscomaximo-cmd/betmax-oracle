"""Tentativas Oracle: paragens automáticas, registo e nada sensível no que é público, com uma conta Oracle falsa."""

import importlib.util
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

RAIZ = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("tentar_oracle", RAIZ / "tentar_oracle.py")
t = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(t)

AGORA = datetime(2026, 12, 10, 12, 13, 5, tzinfo=timezone.utc)
OCID = "ocid1.instance.oc1.eu-madrid-1.anrwiljraaaaaaaaexemplo123"


class Falsa:
    def __init__(self, ip="", a_correr=False, resultado=("FAILED", "Error: 500-InternalError, Out of host capacity."),
                 stack_certa=True, ip_depois=""):
        self.ip, self.a_correr, self.resultado, self.certa, self.ip_depois = ip, a_correr, resultado, stack_certa, ip_depois
        self.applies = 0

    def stack_certa(self):
        return self.certa

    def ip_instancia(self):
        return self.ip_depois if self.applies else self.ip

    def job_a_correr(self):
        return self.a_correr

    def apply(self):
        self.applies += 1
        return self.resultado


class Nunca:
    """Rebenta se o script tocar na conta: os casos de paragem não podem chamar a Oracle."""

    def __getattr__(self, nome):
        raise AssertionError(f"chamou a Oracle ({nome})")


@pytest.fixture
def env():
    enviadas = []
    return enviadas, enviadas.append


def linhas(pasta):
    return (pasta / "tentativas.log").read_text(encoding="utf-8").splitlines()


def publico(pasta, capsys):
    """Tudo o que fica público: o registo, as marcas e a consola (registos das execuções)."""
    return "\n".join([*(f.read_text(encoding="utf-8") for f in pasta.iterdir()), capsys.readouterr().out])


def test_sem_capacidade_regista_uma_linha_no_formato(tmp_path, env):
    enviadas, enviar = env
    oracle = Falsa()
    assert t.tentar(oracle, tmp_path, AGORA, enviar) == "sem capacidade"
    assert oracle.applies == 1
    [linha] = linhas(tmp_path)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} UTC \| .+", linha)
    assert linha.startswith("2026-12-10 12:13:05 UTC | sem capacidade (")
    assert enviadas == [] and not list(tmp_path.glob("*.json"))


def test_registo_so_acrescenta(tmp_path, env):
    t.tentar(Falsa(), tmp_path, AGORA, env[1])
    t.tentar(Falsa(), tmp_path, AGORA, env[1])
    assert len(linhas(tmp_path)) == 2


def test_job_anterior_a_correr_nao_lanca_outro(tmp_path, env):
    oracle = Falsa(a_correr=True)
    assert t.tentar(oracle, tmp_path, AGORA, env[1]) == "job a correr"
    assert oracle.applies == 0
    assert linhas(tmp_path)[-1].endswith("| job anterior ainda a correr")


def test_apply_que_nao_acaba_a_tempo_fica_para_a_seguinte(tmp_path, env):
    assert t.tentar(Falsa(resultado=("IN_PROGRESS", "")), tmp_path, AGORA, env[1]) == "job a correr"
    assert not (tmp_path / "parado.json").exists()


def test_erro_transitorio_so_regista(tmp_path, env):
    enviadas, enviar = env
    r = t.tentar(Falsa(resultado=("FAILED", "Error: 429-TooManyRequests")), tmp_path, AGORA, enviar)
    assert r == "transitório" and enviadas == [] and not (tmp_path / "parado.json").exists()


def test_sucesso_ip_so_no_telegram(tmp_path, env, capsys):
    enviadas, enviar = env
    r = t.tentar(Falsa(resultado=("SUCCEEDED", ""), ip_depois="1.2.3.4"), tmp_path, AGORA, enviar)
    assert r == "criada" and (tmp_path / "criada.json").exists()
    assert enviadas == ["✅ Máquina Oracle criada: 1.2.3.4"]
    assert "1.2.3.4" not in publico(tmp_path, capsys)


def test_instancia_ja_existente_nao_faz_apply(tmp_path, env, capsys):
    enviadas, enviar = env
    oracle = Falsa(ip="5.6.7.8")
    assert t.tentar(oracle, tmp_path, AGORA, enviar) == "criada"
    assert oracle.applies == 0 and enviadas == ["✅ Máquina Oracle criada: 5.6.7.8"]
    assert "5.6.7.8" not in publico(tmp_path, capsys)


def test_criada_json_nao_toca_na_oracle(tmp_path, env):
    (tmp_path / "criada.json").write_text("{}", encoding="utf-8")
    assert t.tentar(Nunca(), tmp_path, AGORA, env[1]) == "já criada: nada a fazer"
    assert env[0] == []


def test_prazo_avisa_uma_unica_vez(tmp_path, env):
    enviadas, enviar = env
    dia24 = datetime(2026, 12, 24, 0, 7, tzinfo=timezone.utc)
    assert t.tentar(Nunca(), tmp_path, dia24, enviar) == "prazo"
    assert t.tentar(Nunca(), tmp_path, dia24.replace(minute=22), enviar) == "prazo terminado: nada a fazer"
    assert enviadas == ["⏹️ Prazo Oracle terminado sem capacidade."]
    assert (tmp_path / "prazo.json").exists()


def test_dia_23_ainda_tenta(tmp_path, env):
    oracle = Falsa()
    t.tentar(oracle, tmp_path, datetime(2026, 12, 23, 23, 52, tzinfo=timezone.utc), env[1])
    assert oracle.applies == 1


def test_erro_que_nao_e_de_capacidade_para(tmp_path, env):
    enviadas, enviar = env
    r = t.tentar(Falsa(resultado=("FAILED", "Error: 400-LimitExceeded")), tmp_path, AGORA, enviar)
    assert r == "parado" and (tmp_path / "parado.json").exists() and len(enviadas) == 1
    assert t.tentar(Nunca(), tmp_path, AGORA, enviar) == "parado: nada a fazer"


def test_erro_com_ocid_e_ip_sai_limpo_no_que_e_publico(tmp_path, env, capsys):
    erro = f"Error: 404-NotAuthorizedOrNotFound, {OCID} em 10.0.0.12 (chave aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99)"
    t.tentar(Falsa(resultado=("FAILED", erro)), tmp_path, AGORA, env[1])
    texto = publico(tmp_path, capsys)
    assert "ocid1." not in texto and "10.0.0.12" not in texto and "aa:bb:cc" not in texto
    assert "<ocid>" in texto and "<ip>" in texto and "<fingerprint>" in texto


def test_erro_do_script_com_ocid_sai_limpo(tmp_path, monkeypatch, env, capsys):
    def rebenta():
        raise RuntimeError(f"GET https://iaas.eu-madrid-1.oraclecloud.com/20160918/instances/{OCID} falhou")

    monkeypatch.setattr(t, "Oracle", rebenta)
    t.main([str(tmp_path)], env[1])
    assert "ocid1." not in publico(tmp_path, capsys)
    assert env[0] == ["⚠️ Tentativa Oracle falhou: RuntimeError"]


def test_stack_inesperada_para_sem_apply(tmp_path, env):
    oracle = Falsa(stack_certa=False)
    assert t.tentar(oracle, tmp_path, AGORA, env[1]) == "parado"
    assert oracle.applies == 0


def test_mensagem_falhada_fica_no_registo(tmp_path):
    def falha(_):
        raise RuntimeError("Telegram falhou (URLError)")

    t.tentar(Falsa(ip="1.2.3.4"), tmp_path, AGORA, falha)
    assert linhas(tmp_path)[-1].endswith("mensagem NÃO enviada: Telegram falhou (URLError)")


def test_telegram_so_para_chat_privado():
    with pytest.raises(RuntimeError, match="nada enviado"):
        t.telegram_admin("x", env={"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ADMIN": ""})
    with pytest.raises(RuntimeError, match="nada enviado"):
        t.telegram_admin("x", env={"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ADMIN": "-100123"})  # um grupo
    with pytest.raises(RuntimeError, match="nada enviado"):
        t.telegram_admin("x", env={"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ADMIN": "123"})


def test_main_sem_segredos_regista_e_nao_rebenta(tmp_path, monkeypatch, env):
    monkeypatch.setattr(t, "Oracle", lambda: (_ for _ in ()).throw(KeyError("OCI_STACK_ID")))
    assert t.main([str(tmp_path)], env[1]) == 0
    assert any("erro transitório do script: KeyError" in l for l in linhas(tmp_path))


def test_erro_do_script_avisa_uma_vez_por_tipo_e_limpa(tmp_path, monkeypatch, env):
    enviadas, enviar = env
    erro = {"e": KeyError("x")}

    def rebenta():
        raise erro["e"]

    monkeypatch.setattr(t, "Oracle", rebenta)
    t.main([str(tmp_path)], enviar)
    t.main([str(tmp_path)], enviar)                      # mesmo tipo na execução seguinte: não repete
    assert enviadas == ["⚠️ Tentativa Oracle falhou: KeyError"]
    erro["e"] = TimeoutError("segredo-nunca-aparece")
    t.main([str(tmp_path)], enviar)                      # tipo novo: avisa, só com o nome do tipo
    assert enviadas[-1] == "⚠️ Tentativa Oracle falhou: TimeoutError" and len(enviadas) == 2
    assert '"tipo": "TimeoutError"' in (tmp_path / "ultimo_erro.json").read_text(encoding="utf-8")

    t.tentar(Falsa(), tmp_path, AGORA, enviar)            # voltou ao "sem capacidade": limpa
    assert not (tmp_path / "ultimo_erro.json").exists()
    erro["e"] = TimeoutError("y")
    t.main([str(tmp_path)], enviar)                      # o mesmo tipo volta a avisar depois de limpo
    assert len(enviadas) == 3


def test_sucesso_limpa_o_ultimo_erro(tmp_path, env):
    (tmp_path / "ultimo_erro.json").write_text('{"tipo": "KeyError"}', encoding="utf-8")
    t.tentar(Falsa(ip="1.2.3.4"), tmp_path, AGORA, env[1])
    assert not (tmp_path / "ultimo_erro.json").exists()


def test_chave_temporaria_600_e_apagada(monkeypatch):
    import os
    import sys
    from types import SimpleNamespace as N

    vistos = {}

    def validar(config):
        vistos["modo"] = os.stat(config["key_file"]).st_mode & 0o777
        vistos["conteudo"] = Path(config["key_file"]).read_text(encoding="utf-8")

    cliente = lambda config: object()
    falso = N(config=N(validate_config=validar), resource_manager=N(ResourceManagerClient=cliente),
              core=N(ComputeClient=cliente, VirtualNetworkClient=cliente))
    monkeypatch.setitem(sys.modules, "oci", falso)
    env = {"OCI_USER": "u", "OCI_FINGERPRINT": "f", "OCI_TENANCY": "t", "OCI_REGION": "eu-madrid-1",
           "OCI_KEY": "CHAVE-FALSA", "OCI_STACK_ID": "s"}
    o = t.Oracle(env)
    assert vistos["conteudo"] == "CHAVE-FALSA\n"
    if os.name != "nt":  # no Windows o chmod só mexe no "só de leitura"
        assert vistos["modo"] == 0o600
    o.fechar()
    assert not Path(o.chave).exists()


def test_workflow_so_por_dispatch_e_com_os_segredos_certos():
    wf = (RAIZ / ".github" / "workflows" / "tentar-oracle.yml").read_text(encoding="utf-8")
    gatilhos = wf.split("on:", 1)[1].split("permissions:", 1)[0]
    assert gatilhos.split() == ["workflow_dispatch:"]  # sem push, pull_request nem schedule
    assert "timeout-minutes: 10" in wf
    assert "group: tentar-oracle" in wf and "cancel-in-progress: false" in wf
    for s in ("OCI_USER", "OCI_FINGERPRINT", "OCI_TENANCY", "OCI_REGION", "OCI_KEY", "OCI_STACK_ID",
              "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ADMIN"):
        assert f"{s}: ${{{{ secrets.{s} }}}}" in wf
    assert "echo $" not in wf and "set -x" not in wf  # nada de variáveis impressas na consola


def test_nada_sensivel_no_codigo():
    for f in [*RAIZ.glob("*.py"), *RAIZ.glob("*.md"), *RAIZ.glob(".github/workflows/*.yml")]:
        texto = f.read_text(encoding="utf-8")
        assert not re.search(r"ocid1\.[a-z]+\.oc1\.[a-z0-9-]*\.[a-z0-9]{20,}", texto), f
        assert "@gmail" not in texto, f
