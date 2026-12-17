package dev.aditya.data.ingestion.model;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import java.time.Instant;
import java.util.Map;
import java.util.UUID;

@JsonIgnoreProperties(ignoreUnknown = true)
public record CommerceEvent(
        UUID eventId, String eventType, String entityType, String entityId, Instant occurredAt,
        int schemaVersion, String source, Map<String, Object> payload) {
}
