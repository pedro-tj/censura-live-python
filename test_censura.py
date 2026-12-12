from censura import BufferAtraso, Detector, carregar_palavras, normalizar


def test_normalizar_tira_acento_e_caixa():
    assert normalizar("BUCÊTA, Caralho!") == "buceta caralho"


def test_detector_acha_palavra_e_frase():
    d = Detector(["caralho", "pau no cu", "cu"])
    assert d.procurar("que caralho foi esse") == ["caralho"]
    assert d.procurar("vai tomar no pau no cu") == ["pau no cu"]
    assert d.procurar("bom dia pessoal") == []
    # palavra dentro de outra não conta
    assert d.procurar("o cuco cantou") == []


def test_lista_do_projeto_carrega():
    palavras = carregar_palavras("palavras.txt")
    assert "caralho" in palavras and len(palavras) > 80
    # nomes/identidades não são palavrão e ficaram de fora
    for fora in ("lula", "bolsonaro", "gay", "negro", "comunista"):
        assert fora not in palavras


def test_buffer_atrasa_e_censura_o_trecho():
    b = BufferAtraso(atraso=1.5)
    b.empurrar(0.0, b"antes")
    b.empurrar(1.0, b"palavrao")
    b.empurrar(2.0, b"depois")
    b.censurar(1.0)
    assert b.retirar(1.4) == []                      # nada sai antes do atraso
    prontos = b.retirar(3.6)
    assert prontos == [(b"antes", False), (b"palavrao", True), (b"depois", False)]
