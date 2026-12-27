package com.vokativ.phoneagent.omplab;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Correlates completed tools to real files; an unrelated edit cannot prove a report revision. */
final class WorkflowToolEvidence {
    private static final java.util.regex.Pattern HASHLINE_HEADERS =
        java.util.regex.Pattern.compile("(?m)^\\[([^\\r\\n]+)#[0-9a-fA-F]{4}\\]\\r?$");
    private static final class Call {
        final String tool;
        final List<File> files;
        Call(String tool, List<File> files) { this.tool = tool; this.files = files; }
    }
    private final File workspace, report;
    private final Map<String, Call> pending = new HashMap<>();
    private final Set<String> seen = new HashSet<>();
    private final List<Call> successful = new ArrayList<>();
    private boolean nonReportMutation;
    private String lastReportMutationTool, lastReportMutationHash, currentReportHash;
    private final Map<File, String> fixtureHashes = new HashMap<>();
    private boolean fixtureMutation;

    WorkflowToolEvidence(File workspace, File report, File... fixtures) throws Exception {
        this.workspace = workspace;
        this.report = report;
        for (File fixture : fixtures) fixtureHashes.put(fixture, sha256(fixture));
        currentReportHash = report.isFile() ? sha256(report) : null;
    }

    void start(String id, String tool, String path, String editInput) throws IOException {
        if (id == null || id.isEmpty() || tool == null || tool.isEmpty() || !seen.add(id))
            throw new IOException("Missing or duplicate tool identity");
        List<File> targets = new ArrayList<>();
        if ("edit".equals(tool)) {
            // Hashline headers, not an extra model-supplied path field, are authoritative.
            java.util.regex.Matcher headers = HASHLINE_HEADERS.matcher(editInput == null ? "" : editInput);
            while (headers.find()) targets.add(resolve(headers.group(1)));
        } else if (path != null && !path.isEmpty()) targets.add(resolve(path));
        pending.put(id, new Call(tool, targets));
    }

    private File resolve(String path) {
        if (path.length() > 1 && ((path.startsWith("\"") && path.endsWith("\""))
                || (path.startsWith("'") && path.endsWith("'"))))
            path = path.substring(1, path.length() - 1);
        File candidate = new File(path);
        return candidate.isAbsolute() ? candidate : new File(workspace, path);
    }

    void end(String id, boolean error, String resultPath, String oldText, String newText) throws Exception {
        Call call = pending.remove(id);
        if (call == null) throw new IOException("Tool completion without matching start");
        boolean mutation = "write".equals(call.tool) || "edit".equals(call.tool);
        boolean reportTarget = !call.files.isEmpty();
        for (File file : call.files) reportTarget &= sameFile(file, report);
        for (Map.Entry<File, String> fixture : fixtureHashes.entrySet())
            fixtureMutation |= !fixture.getKey().isFile() || !sha256(fixture.getKey()).equals(fixture.getValue());
        if (mutation && !reportTarget && !error) nonReportMutation = true;
        if (error) return;
        successful.add(call);
        if (mutation && reportTarget) {
            if ("edit".equals(call.tool)) {
                boolean diffBound = resultPath != null && sameFile(resolve(resultPath),report)
                    && oldText != null && newText != null && !oldText.equals(newText)
                    && sha256Text(oldText).equals(currentReportHash);
                lastReportMutationTool = diffBound ? "edit" : "unproven_edit";
                lastReportMutationHash = newText == null ? null : sha256Text(newText);
            } else {
                lastReportMutationTool = resultPath != null && sameFile(resolve(resultPath),report) ? "write" : "unproven_write";
                lastReportMutationHash = sha256(report);
            }
            currentReportHash = lastReportMutationHash;
        }
    }

    boolean completed(String tool, File target) {
        for (Call call : successful)
            if (tool.equals(call.tool))
                for (File file : call.files) if (sameFile(file, target)) return true;
        return false;
    }

    boolean finalReportCameFrom(String tool) throws Exception {
        return pending.isEmpty() && !nonReportMutation && !fixtureMutation && tool.equals(lastReportMutationTool)
            && report.isFile() && sha256(report).equals(lastReportMutationHash);
    }

    boolean nonReportMutationObserved() { return nonReportMutation; }
    boolean fixtureMutationObserved() { return fixtureMutation; }

    private static boolean sameFile(File candidate, File target) {
        if (candidate == null) return false;
        try { return Files.isSameFile(candidate.toPath(), target.toPath()); }
        catch (IOException e) { return false; }
    }

    static String sha256(File file) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] buffer = new byte[8192];
        try (FileInputStream input = new FileInputStream(file)) {
            int count;
            while ((count = input.read(buffer)) != -1) digest.update(buffer, 0, count);
        }
        return hex(digest.digest());
    }

    private static String sha256Text(String text) throws Exception {
        return hex(MessageDigest.getInstance("SHA-256").digest(text.getBytes(java.nio.charset.StandardCharsets.UTF_8)));
    }

    private static String hex(byte[] bytes) {
        StringBuilder result = new StringBuilder(64);
        for (byte value : bytes) {
            result.append(Character.forDigit((value >>> 4) & 15, 16));
            result.append(Character.forDigit(value & 15, 16));
        }
        return result.toString();
    }
}
