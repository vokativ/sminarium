package com.vokativ.phoneagent.authlab;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

/**
 * What the app's broker does with the shared rules file (tests/test_acp_shared_rules.py compares it with agentd's broker): loads FILE with
 * AcpFrames.useRulesFile, prints "sha256 <hex>", then for each JSON value on a line of standard input the serialized AcpFrames.clean of it.
 * Exit 3 and "refused: <why>" when the file is missing or invalid (the app then starts no ACP broker). Not shipped.
 *
 *     java -cp CLASSES com.vokativ.phoneagent.authlab.AcpRulesProbe FILE < values.jsonl
 */
public final class AcpRulesProbe {
    public static void main(String[] args) throws Exception {
        try {
            AcpFrames.useRulesFile(new File(args[0]));
        } catch (java.io.IOException | RuntimeException refused) {
            System.out.println("refused: " + refused.getMessage());
            System.exit(3);
        }
        System.out.println("sha256 " + AcpFrames.rulesSha256());
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        for (String line; (line = in.readLine()) != null; ) System.out.println(AcpJson.write(AcpFrames.clean(AcpJson.parse(line), null, new boolean[1])));
    }
}
