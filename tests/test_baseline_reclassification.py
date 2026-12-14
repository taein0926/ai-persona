import importlib
from pathlib import Path

import pytest


def test_obsolete_classification_cleanup_is_scoped_and_keeps_inputs_and_results(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path('scripts').resolve()))
    module = importlib.import_module('reclassify_population_200')
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    directory = tmp_path/'output/gaehwasan/populations/200'
    directory.mkdir(parents=True)
    keep = ['persona_source.json','scenario.json','nemotron_personas_200.jsonl',
            'additional_personas.jsonl','source_pages/0000.json',
            'profile_preparations/full_persona/full_persona_traits_v3/profiles.json',
            'baseline_motion_response_v5/mapping_cache/new.json']
    old = ['additional_source.json','persona_source.audit.json','verification.json',
           'api_verification.json','mapping_cache/ollama/old.json']
    for name in keep + old:
        path = directory/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
    result = tmp_path/'output/simulation_runs/20261103T120134/results.json'
    result.parent.mkdir(parents=True)
    result.write_text('보존')
    with pytest.raises(ValueError, match='밖에서는'):
        module.discard_old_classifications(result.parent)
    module.discard_old_classifications(directory)
    assert all((directory/name).read_text() == name for name in keep)
    assert all(not (directory/name).exists() for name in old)
    assert result.read_text() == '보존'


def test_prompt_revision_cannot_reuse_previous_mapping_cache(tmp_path, monkeypatch):
    from persona_evac.llm import ollama
    from persona_evac.schemas import PersonaProfile
    from test_ollama import client
    from test_baseline_profile import payload
    monkeypatch.setenv('OLLAMA_MODEL','qwen3:4b')
    monkeypatch.setenv('OLLAMA_BASE_URL','http://localhost:11434')
    calls = []
    def generate(body):
        calls.append(body)
        return payload()
    provider = ollama.OllamaProvider(tmp_path, client(generate))
    person = PersonaProfile(uuid='same-person', age=45)
    current_policy, current_prompt = ollama.BASELINE_POLICY, ollama.MAPPING_PROMPT
    monkeypatch.setattr(ollama, 'BASELINE_POLICY', 'baseline_levels_summary_v4')
    monkeypatch.setattr(ollama, 'MAPPING_PROMPT', '이전 분류 기준')
    provider.map(person, {})
    monkeypatch.setattr(ollama, 'BASELINE_POLICY', current_policy)
    monkeypatch.setattr(ollama, 'MAPPING_PROMPT', current_prompt)
    provider.map(person, {})
    provider.map(person, {})
    assert len(calls) == 2
    assert calls[0]['messages'][0]['content'] != calls[1]['messages'][0]['content']
