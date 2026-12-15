"""Unit tests for ProseSanitizer and detector<->sanitizer symmetry invariants."""

from __future__ import annotations

from slopvet.detector import ProseDetector
from slopvet.sanitizer import ProseSanitizer


def test_remove_invisible_chars() -> None:
    sanitizer = ProseSanitizer(lang="en")
    cleaned, count = sanitizer.remove_invisible_chars("Hello\u200b World\ufeff!")
    assert cleaned == "Hello World!"
    assert count == 2


def test_remove_bidi_and_word_joiner() -> None:
    sanitizer = ProseSanitizer(lang="pt")
    cleaned, count = sanitizer.remove_invisible_chars("abc\u202edef\u2060ghi\u2066jkl")
    assert cleaned == "abcdefghijkl"
    assert count == 3


def test_variation_selector_after_emoji_kept_stray_removed() -> None:
    sanitizer = ProseSanitizer(lang="pt")
    cleaned, count = sanitizer.remove_invisible_chars("Feito \u2714\ufe0f com sucesso\ufe0f.")
    assert cleaned == "Feito \u2714\ufe0f com sucesso."
    assert count == 1


def test_normalize_typography_full() -> None:
    sanitizer = ProseSanitizer(lang="pt")
    text = (
        "\u201cAspas\u201d e \u2018simples\u2019 com reticências\u2026 "
        "e espaço\u00a0duro\u2028fim"
    )
    cleaned, count = sanitizer.normalize_typography(text)
    assert cleaned == '"Aspas" e \'simples\' com reticências... e espaço duro\nfim'
    assert count == 7


def test_deslop_pt_capitalizes_sentence_start() -> None:
    sanitizer = ProseSanitizer(lang="pt")
    text = "É importante ressaltar que no cenário atual o software é um divisor de águas."
    res = sanitizer.clean(text)
    assert "É importante ressaltar que" not in res.cleaned_text
    assert res.cleaned_text.startswith("Hoje,"), res.cleaned_text
    assert "um marco" in res.cleaned_text


def test_deslop_preserves_mixed_case_brand_words() -> None:
    sanitizer = ProseSanitizer(lang="pt")
    res = sanitizer.clean("É importante ressaltar que iPhone é popular.")
    assert res.cleaned_text.startswith("iPhone é popular"), res.cleaned_text


def test_deslop_en_basic() -> None:
    sanitizer = ProseSanitizer(lang="en")
    res = sanitizer.clean("We must delve into this problem. It is a testament to our team.")
    assert "delve into" not in res.cleaned_text
    assert "explore" in res.cleaned_text
    assert "evidence of" in res.cleaned_text


def test_deslop_en_with_curly_apostrophe() -> None:
    sanitizer = ProseSanitizer(lang="en")
    res = sanitizer.clean("It\u2019s worth noting that the fix works.")
    assert res.cleaned_text.startswith("The fix works"), res.cleaned_text


def test_every_pt_slop_pattern_has_working_sanitizer_counterpart() -> None:
    sample_pt = (
        "É importante ressaltar que sim. No cenário atual tudo mudou. "
        "No mundo de hoje nada para. No mundo contemporâneo segue. "
        "Vale a pena notar o efeito. Vale lembrar que existe. Em suma, foi. "
        "Em conclusão, fim. Por fim, mas não menos importante, ok. "
        "Como mencionado anteriormente, segue. Um divisor de águas real. "
        "Desempenha um papel fundamental na rede. Uma ampla gama de itens. "
        "Uma vasta gama de casos. Um vislumbre de futuro. "
        "Mergulhar fundo em dados. Desvendar os segredos do código. "
        "Farol de esperança para nós. Tapeçaria cultural rica. "
        "Um testemunho de força. Essencial para garantir acesso. "
        "Sempre em constante evolução aqui. Impulsionar o crescimento já. "
        "Podemos concluir que deu certo. É inegável que houve avanço. "
        "Cabe destacar que funciona. Nos dias de hoje corre. "
        "Diante desse cenário agimos. Cada vez mais presente na rotina. "
        "Uma verdadeira revolução no setor. Mudança de paradigma total. "
        "Abordagem holística do tema. Embarcar em uma jornada nova. "
        "Elevar o nível do time. Desbloquear o potencial da equipe. "
        "É fundamental compreender o contexto."
    )
    detector = ProseDetector(lang="pt")
    before = detector.find_slop(sample_pt)
    assert len(before) == 36

    cleaned = ProseSanitizer(lang="pt").clean(sample_pt).cleaned_text
    leftovers = detector.find_slop(cleaned)
    assert leftovers == []


def test_every_en_slop_pattern_has_working_sanitizer_counterpart() -> None:
    sample_en = (
        "Let us delve into this. A testament to the work. "
        "A tapestry of ideas. A beacon of hope. A crucial role here. "
        "A pivotal moment came. A real game-changer arrived. "
        "It is important to note that it works. "
        "In today's fast-paced world we move. In today's world we act. "
        "In today's digital landscape we build. "
        "Navigating the landscape of tech. Harnessing the power of data. "
        "Unleashing the potential of teams. A myriad of options. "
        "A plethora of tools. Fostering a sense of trust. "
        "Poised to grow fast. It underscores the need for care. "
        "A vibrant ecosystem thrives. In conclusion, done. "
        "Last but not least, thanks. An ever-evolving field. "
        "An ever-changing market. In the realm of science. "
        "At the end of the day, results. When it comes to quality, yes. "
        "It's worth noting the gain. Needless to say, it shipped. "
        "Embark on a journey now. Dive deep into the code. "
        "A treasure trove of data. A paradigm shift occurred. "
        "A holistic approach helps. It seamlessly integrates here. "
        "Elevate your writing today. Unlock the full potential of it. "
        "A seamless refactor landed. A comprehensive overview follows. "
        "Leverage the power of parsers. A cutting-edge tool ships. "
        "This paves the way for checks. Teams at the forefront of testing. "
        "We bridge the gap between docs and code. "
        "Automation is a double-edged sword. It serves as a reminder. "
        "Take a deep dive into metrics."
    )
    detector = ProseDetector(lang="en")
    before = detector.find_slop(sample_en)
    assert len({m.rule_id for m in before}) == 45

    cleaned = ProseSanitizer(lang="en").clean(sample_en).cleaned_text
    leftovers = detector.find_slop(cleaned)
    assert leftovers == []


def test_sanitizer_is_idempotent() -> None:
    sanitizer = ProseSanitizer(lang="en")
    sample = "It\u2019s worth noting that we delve into a myriad of tools\u200b today."
    once = sanitizer.clean(sample).cleaned_text
    twice = sanitizer.clean(once).cleaned_text
    assert twice == once
