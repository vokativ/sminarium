package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.TreeMap;

/**
 * Plain-JVM driver for the office verifier's parsing in Tasks.java (no Android needed). For each directory given
 * (report.docx, summary.xlsx, totals.txt with "Region=total" lines) prints: name, TAB, the DOCX regions not paired
 * with their total, TAB, the same for XLSX (comma-separated). Run by lab/linux-vm/tests/test_vm_suite.py, which
 * compares the output with vm_suite.py's on the same files.
 */
public final class OfficeCheck {
    public static void main(String[] args) throws Exception {
        for (String arg : args) {
            File dir = new File(arg);
            TreeMap<String, Integer> totals = new TreeMap<>();
            for (String line : new String(Files.readAllBytes(new File(dir, "totals.txt").toPath()), StandardCharsets.UTF_8).split("\n")) {
                if (line.isEmpty()) continue;
                String[] pair = line.split("=", 2);
                totals.put(pair[0], Integer.parseInt(pair[1]));
            }
            String document = Tasks.zipEntry(new File(dir, "report.docx"), "word/document.xml");
            String sheet = Tasks.zipEntry(new File(dir, "summary.xlsx"), "xl/worksheets/sheet1.xml");
            String strings = Tasks.zipEntry(new File(dir, "summary.xlsx"), "xl/sharedStrings.xml");
            System.out.println(dir.getName() + "\t" + String.join(",", Tasks.unpaired(Tasks.docxRows(document), totals))
                + "\t" + String.join(",", Tasks.unpaired(Tasks.xlsxRows(sheet, strings), totals)));
        }
    }
}
