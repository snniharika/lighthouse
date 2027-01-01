local function event_details(message)
    local username, address, port = string.match(
        message,
        "^Failed %S+ for invalid user (%S+) from ([%x%.:]+) port (%d+)"
    )
    if username then
        return "ssh_authentication_failure", "failed_login", "HIGH",
            "failure", username, address, port
    end

    username, address, port = string.match(
        message,
        "^Failed %S+ for (%S+) from ([%x%.:]+) port (%d+)"
    )
    if username then
        return "ssh_authentication_failure", "failed_login", "HIGH",
            "failure", username, address, port
    end

    username, address, port = string.match(
        message,
        "^Invalid user (%S+) from ([%x%.:]+) port (%d+)"
    )
    if username then
        return "ssh_invalid_user", "ssh_invalid_user", "HIGH",
            "failure", username, address, port
    end

    username, address, port = string.match(
        message,
        "^Accepted %S+ for (%S+) from ([%x%.:]+) port (%d+)"
    )
    if username then
        return "ssh_authentication_success", "successful_login", "MEDIUM",
            "success", username, address, port
    end

    username = string.match(message, "session opened for user ([^%s%(]+)")
    if username then
        return "ssh_session_opened", "ssh_session_opened", "LOW",
            "success", username
    end

    username = string.match(message, "session closed for user ([^%s%(]+)")
    if username then
        return "ssh_session_closed", "ssh_session_closed", "LOW",
            "success", username
    end
end

function normalize_ssh(_tag, timestamp, record)
    local message = record["MESSAGE"]
    if type(message) ~= "string" then
        return -1, timestamp, record
    end

    local event_type, normalized_message, severity, outcome, username,
        address, port = event_details(message)
    if not event_type then
        return -1, timestamp, record
    end

    local hostname = record["_HOSTNAME"]
    if type(hostname) ~= "string" or hostname == "" then
        return -1, timestamp, record
    end

    local source = address or hostname

    local metadata = {
        event_category = "authentication",
        event_type = event_type,
        outcome = outcome,
        hostname = hostname,
        original_message = message,
    }

    local process = record["_COMM"]
    if type(process) == "string" and process ~= "" then
        metadata.process = process
    end
    if username then
        metadata.username = username
    end
    if address then
        metadata.source_ip = address
    end
    if port then
        metadata.source_port = tonumber(port)
    end

    local cursor = record["__CURSOR"]
    local normalized = {
        source = source,
        severity = severity,
        message = normalized_message,
        metadata = metadata,
    }
    if type(cursor) == "string" and cursor ~= "" then
        local idempotency_key = hostname .. ":" .. cursor
        if #idempotency_key <= 255 then
            normalized.idempotency_key = idempotency_key
        end
    end

    return 1, timestamp, normalized
end
