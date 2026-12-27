package com.vokativ.phoneagent.authlab;

import com.google.zxing.BarcodeFormat;
import com.google.zxing.DecodeHintType;
import com.google.zxing.EncodeHintType;
import com.google.zxing.MultiFormatReader;
import com.google.zxing.WriterException;
import com.google.zxing.common.BitMatrix;
import com.google.zxing.qrcode.QRCodeWriter;
import com.google.zxing.qrcode.decoder.ErrorCorrectionLevel;

import java.util.Collections;
import java.util.EnumMap;
import java.util.Map;

/**
 * The one place that says how the pairing code is drawn and read (docs/PHONE_CLIENT.md section 3): QrView draws what {@link #encode}
 * makes, ScanActivity reads with {@link #reader}. Plain Java over ZXing core, no Android classes, so the workstation test
 * (tests/test_qr.py) runs the same encoder and decoder settings the app does.
 */
final class Qr {
    /** The quiet zone around the code, in modules; scanners expect four. */
    static final int QUIET_MODULES = 4;

    private Qr() { }

    /** The module matrix for {@code text}, one cell per module and the quiet zone included. WriterException if it does not fit a QR code. */
    static BitMatrix encode(String text) throws WriterException {
        Map<EncodeHintType, Object> hints = new EnumMap<>(EncodeHintType.class);
        hints.put(EncodeHintType.CHARACTER_SET, "UTF-8");
        hints.put(EncodeHintType.ERROR_CORRECTION, ErrorCorrectionLevel.M);
        hints.put(EncodeHintType.MARGIN, QUIET_MODULES);
        return new QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 0, 0, hints);
    }

    /** A reader that looks for QR codes only, and hard. One per thread: ZXing's reader keeps state between frames. */
    static MultiFormatReader reader() {
        Map<DecodeHintType, Object> hints = new EnumMap<>(DecodeHintType.class);
        hints.put(DecodeHintType.POSSIBLE_FORMATS, Collections.singletonList(BarcodeFormat.QR_CODE));
        hints.put(DecodeHintType.TRY_HARDER, Boolean.TRUE);
        MultiFormatReader reader = new MultiFormatReader();
        reader.setHints(hints);
        return reader;
    }
}
