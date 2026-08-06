import pytest
from task_status import get_task_by_id, download_task_results, poll_task_completion


MOCK_TOKEN = "mock-token"


def test_get_task_by_id_polling(make_mock_task_requests):
    """Test polling task status until completion."""
    mock_data = make_mock_task_requests(task_complete=True, task_error=False)
    task_id = mock_data["task_id"]
    
    # Poll for task completion (will need 2 attempts: running, then complete)
    task = get_task_by_id(task_id, token=MOCK_TOKEN, max_retries=5, poll_interval=0.1)
    
    assert task["id"] == task_id
    assert "endTime" in task
    assert task["isError"] is False
    assert mock_data["call_count"]["task_calls"] >= 2


def test_download_task_results(make_mock_task_requests):
    """Test downloading task results by file ID."""
    mock_data = make_mock_task_requests()
    file_id = mock_data["file_id"]
    
    results = download_task_results(file_id, token=MOCK_TOKEN)
    
    assert isinstance(results, list)
    assert len(results) > 0
    assert results[0]["deviceUuid"] == "7baf60e9-efc2-4f00-bb70-c40dfea2bb2c"
    assert "commandResponses" in results[0]


def test_poll_task_completion_success(make_mock_task_requests):
    """Test full poll-to-completion workflow with successful task."""
    mock_data = make_mock_task_requests(task_complete=True, task_error=False)
    task_id = mock_data["task_id"]
    
    result = poll_task_completion(task_id, token=MOCK_TOKEN, max_retries=5, poll_interval=0.1)
    
    assert "task" in result
    assert "results" in result
    assert result["task"]["isError"] is False
    assert result["results"] is not None


def test_poll_task_completion_task_error(make_mock_task_requests):
    """Test that poll_task_completion raises exception when task fails."""
    mock_data = make_mock_task_requests(task_complete=True, task_error=True)
    task_id = mock_data["task_id"]
    
    with pytest.raises(Exception) as exc:
        poll_task_completion(task_id, token=MOCK_TOKEN, max_retries=5, poll_interval=0.1)
    
    assert "Task" in str(exc.value)
    assert "failed" in str(exc.value).lower()
