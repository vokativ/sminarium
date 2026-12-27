package com.vokativ.phoneagent.omplab;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Comparator;
import java.util.stream.Stream;

/** JDK-only regression checks for the wrong-file-edit/fixture-mutation false pass. */
public final class WorkflowToolEvidenceTest {
    private static void check(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }
    private static void save(Path file, String text) throws Exception {
        Files.write(file, text.getBytes(StandardCharsets.UTF_8));
    }
    public static void main(String[] args) throws Exception {
        Path root = Files.createTempDirectory("omp-workflow-gate-");
        try {
            Path brief = root.resolve("brief.md"), offers = root.resolve("offers.csv"), report = root.resolve("report.md");
            String original = "Maximum delivery: 7 days\n", changed = "Maximum delivery: 10 days\n";
            save(brief, original); save(offers, "Maple,110,3\nBirch,95,9\n"); save(report, "Maple 110 3\n");

            WorkflowToolEvidence wrongFile = new WorkflowToolEvidence(root.toFile(), report.toFile(), brief.toFile(), offers.toFile());
            wrongFile.start("wrong", "edit", "report.md", "[brief.md#CC3D]\nPUT 1.=1:\n+Maximum delivery: 10 days");
            save(brief, changed);
            wrongFile.end("wrong", false, brief.toString(), original, changed);
            save(brief, original); // Restoring the fixture must not erase the observed mutation.
            wrongFile.start("rewrite", "write", "report.md", null);
            save(report, "Birch 95 9\n");
            wrongFile.end("rewrite", false, report.toString(), null, null);
            check(!wrongFile.completed("edit", report.toFile()), "A spoofed path must not replace the authoritative hashline target");
            check(wrongFile.fixtureMutationObserved(), "Fixture mutation must persist even after restoration");
            check(!wrongFile.finalReportCameFrom("edit"), "Fixture edit plus report write cannot prove report edit");

            save(report, "Maple 110 3\n");
            Path alias = root.resolve("report-alias.md"); Files.createSymbolicLink(alias, report.getFileName());
            WorkflowToolEvidence correct = new WorkflowToolEvidence(root.toFile(), report.toFile(), brief.toFile(), offers.toFile());
            correct.start("valid", "edit", null, "[report-alias.md#ABCD]\nPUT 1.=1:\n+Birch 95 9");
            save(report, "Birch 95 9\n");
            correct.end("valid", false, report.toString(), "Maple 110 3\n", "Birch 95 9\n");
            check(correct.completed("edit", report.toFile()) && correct.finalReportCameFrom("edit"), "A real alias-bound edit and native old/new chain must pass");
            correct.start("pending", "read", "offers.csv", null);
            check(!correct.finalReportCameFrom("edit"), "A started tool without completion must prevent settlement");
            correct.end("pending", false, null, null, null);
            save(report, "Unexpected overwrite\n");
            check(!correct.finalReportCameFrom("edit"), "Disk bytes changed after the edit must fail provenance");

            save(report, "Maple 110 3\n");
            WorkflowToolEvidence overwritten = new WorkflowToolEvidence(root.toFile(), report.toFile(), brief.toFile(), offers.toFile());
            overwritten.start("edit", "edit", null, "[report.md#ABCD]\nPUT 1.=1:\n+Birch 95 9");
            save(report, "Birch 95 9\n");
            overwritten.end("edit", false, report.toString(), "Maple 110 3\n", "Birch 95 9\n");
            overwritten.start("write", "write", "report.md", null); save(report, "Birch 95 9 with rewrite\n");
            overwritten.end("write", false, report.toString(), null, null);
            check(!overwritten.finalReportCameFrom("edit"), "An edit followed by a full rewrite cannot prove final edit provenance");

            WorkflowToolEvidence failed = new WorkflowToolEvidence(root.toFile(), report.toFile(), brief.toFile(), offers.toFile());
            failed.start("failed", "edit", null, "[report.md#ABCD]\nPUT 1.=1:\n+Birch");
            failed.end("failed", true, null, null, null);
            check(!failed.completed("edit", report.toFile()) && !failed.finalReportCameFrom("edit"), "Failed edits cannot pass");
            WorkflowToolEvidence misbound = new WorkflowToolEvidence(root.toFile(), report.toFile(), brief.toFile(), offers.toFile());
            misbound.start("misbound", "write", "report.md", null);
            save(report, "Rewritten report\n");
            misbound.end("misbound", false, brief.toString(), null, null);
            check(!misbound.finalReportCameFrom("write"), "A model path cannot override a mismatched native resolved write path");
            System.out.println("PASS: wrong-file/path-spoof rejection, immutable-fixture history, real alias edit, native diff/disk provenance, overwrite precedence, failed edit, pending completion, native write target");
        } finally {
            try (Stream<Path> files = Files.walk(root)) {
                for (Path file : (Iterable<Path>) files.sorted(Comparator.reverseOrder())::iterator) Files.delete(file);
            }
        }
    }
}
