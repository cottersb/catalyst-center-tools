"""
Task status module for Cisco Catalyst Center API.
Handles task polling, status retrieval, and result downloading.
"""

import json
import time

import requests

import catalyst_endpoints
import catalyst_shapes
import config


def _auth_headers(token):
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "X-Auth-Token": token,
    }


def _get_task(controller, task_id, headers):
    """GET the task on whichever path this release serves. Returns (response, variant)."""
    return catalyst_endpoints.call_variants(
        controller,
        "task",
        lambda url, variant: requests.get(url, headers=headers, verify=controller.verify_ssl),
        task_id=task_id,
    )


def get_task_by_id(task_id, token, max_retries=30, poll_interval=1, max_interval=30, controller=None):
    """
    Poll task status until completion or max retries reached.

    Args:
        task_id (str): Task ID to monitor
        token (str): Authentication token
        max_retries (int): Maximum number of poll attempts
        poll_interval (int|float): Base seconds between polls
        max_interval (int|float): Cap for exponential backoff

    Returns:
        dict: Task response object

    Raises:
        Exception: If polling fails or task does not complete in time
    """
    controller = config.resolve_controller(controller)
    headers = _auth_headers(token)

    for attempt in range(max_retries):
        try:
            response, variant = _get_task(controller, task_id, headers)
            response.raise_for_status()
            task_data = response.json()
            task_obj = catalyst_shapes.normalize_task(
                task_data.get("response", {}), variant.shape
            )

            # Complete when endTime is present
            if "endTime" in task_obj:
                print(f"Task {task_id} completed after {attempt + 1} attempts")
                return task_obj

            # Still running — sleep before next attempt (was previously dead code after return)
            print(f"Task {task_id} still running... (attempt {attempt + 1}/{max_retries})")
            if attempt < max_retries - 1:
                sleep_time = min(max_interval, poll_interval * (2 ** attempt))
                time.sleep(sleep_time)

        except requests.exceptions.RequestException as e:
            raise Exception(f"Failed to fetch task status: {str(e)}")
        except (ValueError, KeyError) as e:
            raise Exception(f"Failed to parse task response: {str(e)}")

    raise Exception(
        f"Task {task_id} did not complete within {max_retries} poll attempts"
    )


def wait_for_task(task_id, token, timeout=120.0, poll_interval=5.0, controller=None):
    """
    Wait for task completion; return progress string or None on failure/timeout.

    Matches the control flow of the working catalystcentersdk script, using
    raw REST instead of the SDK.
    """
    controller = config.resolve_controller(controller)
    headers = _auth_headers(token)
    start = time.monotonic()

    while time.monotonic() - start < timeout:
        try:
            response, variant = _get_task(controller, task_id, headers)
            response.raise_for_status()
            task_obj = catalyst_shapes.normalize_task(
                response.json().get("response", {}), variant.shape
            )

            if task_obj.get("isError", False):
                print(
                    f"Task {task_id} failed: "
                    f"{task_obj.get('failureReason') or task_obj.get('progress') or 'Unknown error'}"
                )
                return None

            if task_obj.get("endTime") is not None:
                print(f"Task {task_id} completed")
                return task_obj.get("progress")

            print(f"Task {task_id} still running...")
        except requests.exceptions.RequestException as e:
            print(f"Error polling task {task_id}: {e}")

        time.sleep(poll_interval)

    print(f"Task {task_id} timed out after {timeout:.1f}s")
    return None


def extract_file_id(progress):
    """
    Extract fileId from task progress.

    Progress is typically a JSON string: '{"fileId": "abc123"}'
    """
    if not progress:
        return None
    try:
        if isinstance(progress, dict):
            return progress.get("fileId")
        return json.loads(progress).get("fileId")
    except (json.JSONDecodeError, AttributeError, TypeError):
        return catalyst_shapes.file_id_from_text(progress)


def download_task_results(file_id, token, controller=None):
    """
    Download task results by file ID.

    Args:
        file_id (str): File ID from task progress
        token (str): Authentication token

    Returns:
        list|dict: Parsed command responses (usually a list of per-device records)

    Raises:
        Exception: If download fails
    """
    controller = config.resolve_controller(controller)
    headers = _auth_headers(token)

    try:
        response, _variant = catalyst_endpoints.call_variants(
            controller,
            "file",
            lambda url, variant: requests.get(
                url, headers=headers, verify=controller.verify_ssl
            ),
            file_id=file_id,
        )
        response.raise_for_status()
        try:
            results = response.json()
        except ValueError:
            results = json.loads(response.text)
        print(f"Downloaded results for file {file_id}")
        return results
    except requests.exceptions.RequestException as e:
        raise Exception(f"Failed to download task results: {str(e)}")
    except (ValueError, json.JSONDecodeError) as e:
        raise Exception(f"Failed to parse results: {str(e)}")


def download_and_parse_file(file_id, token, controller=None):
    """
    Download and parse a command-runner result file.

    Returns parsed data, or None on failure (so batch loops can continue).
    """
    try:
        print(f"Downloading file with ID: {file_id}")
        parsed = download_task_results(file_id, token, controller=controller)
        count = len(parsed) if isinstance(parsed, list) else 1
        print(f"Successfully downloaded and parsed file with {count} device record(s)")
        return parsed
    except Exception as e:
        print(f"Error downloading file {file_id}: {e}")
        return None


def poll_task_completion(task_id, token, max_retries=30, poll_interval=1, max_interval=30, controller=None):
    """
    Poll task and return results if successful (retry-based variant used by tests).
    """
    task_obj = get_task_by_id(
        task_id,
        token,
        max_retries=max_retries,
        poll_interval=poll_interval,
        max_interval=max_interval,
        controller=controller,
    )

    if task_obj.get("isError", False):
        raise Exception(
            f"Task {task_id} failed: {task_obj.get('errorMessage', 'Unknown error')}"
        )

    file_id = extract_file_id(task_obj.get("progress"))
    if file_id:
        results = download_task_results(file_id, token, controller=controller)
        return {"task": task_obj, "results": results}

    progress_str = task_obj.get("progress", "{}")
    print(f"Could not extract fileId from progress field: {progress_str}")
    return {"task": task_obj, "results": None}
