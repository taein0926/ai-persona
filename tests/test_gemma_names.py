import pytest
from pydantic import ValidationError
from persona_evac.integration.station import StationRequest

def test_legacy_gemma_mode_is_normalized_without_enabling_larger_inputs():
    assert StationRequest(behavior_mode='qwen').behavior_mode=='gemma'
    assert StationRequest(behavior_mode='gemma').behavior_mode=='gemma'
    with pytest.raises(ValidationError):StationRequest(agent_count=200)
    with pytest.raises(ValidationError):StationRequest(fire_mode='stair_fire')
