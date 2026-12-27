package com.vokativ.phoneagent.authlab;

/**
 * Reads the path data of an SVG {@code <path d="...">} (the commands M L H V C S Q T A Z, absolute and relative) and replays it as moves, lines and cubic
 * curves. The file-type icons (docs/ACP_CLIENT.md, Tabler Icons, MIT) are drawn from their path data this way: {@link AcpIcons} feeds an Android
 * {@code Path}; no image file and no SVG is read at run time, only the strings written into {@link AcpIcons}. Plain Java, the workstation checks it.
 */
final class AcpSvgPath {
    /** Where the curves go: an Android {@code Path} in the app, a recorder in the checks. */
    interface Sink {
        void moveTo(float x, float y);

        void lineTo(float x, float y);

        void cubicTo(float x1, float y1, float x2, float y2, float x, float y);

        void close();
    }

    private final String data;
    private final Sink sink;
    private int at;
    private double x, y, startX, startY, lastControlX, lastControlY;
    private char previous;

    private AcpSvgPath(String data, Sink sink) { this.data = data; this.sink = sink; }

    /** Replays {@code data} into {@code sink}; {@link IllegalArgumentException} for data it cannot read (the icons are fixed strings, so that is a bug). */
    static void parse(String data, Sink sink) { new AcpSvgPath(data, sink).run(); }

    private void run() {
        char command = 0;
        while (true) {
            skipSeparators();
            if (at >= data.length()) return;
            char c = data.charAt(at);
            if (Character.isLetter(c)) {
                command = c;
                at++;
                if (command == 'Z' || command == 'z') {
                    sink.close();
                    x = startX; y = startY;
                    previous = 'z';
                    continue;
                }
            } else if (command == 0 || command == 'Z' || command == 'z') {
                throw new IllegalArgumentException("number with no command at " + at);
            }
            execute(command);
            if (command == 'M') command = 'L';
            else if (command == 'm') command = 'l';
        }
    }

    private void execute(char command) {
        if (previous == 0 && Character.toUpperCase(command) != 'M') throw new IllegalArgumentException("a path starts with a move");
        boolean relative = Character.isLowerCase(command);
        double ox = relative ? x : 0, oy = relative ? y : 0;
        switch (Character.toUpperCase(command)) {
            case 'M': {
                x = ox + number(); y = oy + number();
                startX = x; startY = y;
                sink.moveTo((float) x, (float) y);
                previous = 'M';
                break;
            }
            case 'L': {
                x = ox + number(); y = oy + number();
                sink.lineTo((float) x, (float) y);
                previous = 'L';
                break;
            }
            case 'H': {
                x = ox + number();
                sink.lineTo((float) x, (float) y);
                previous = 'L';
                break;
            }
            case 'V': {
                y = oy + number();
                sink.lineTo((float) x, (float) y);
                previous = 'L';
                break;
            }
            case 'C': {
                double x1 = ox + number(), y1 = oy + number(), x2 = ox + number(), y2 = oy + number(), nx = ox + number(), ny = oy + number();
                cubic(x1, y1, x2, y2, nx, ny);
                break;
            }
            case 'S': {
                double x1 = previous == 'C' ? 2 * x - lastControlX : x, y1 = previous == 'C' ? 2 * y - lastControlY : y;
                double x2 = ox + number(), y2 = oy + number(), nx = ox + number(), ny = oy + number();
                cubic(x1, y1, x2, y2, nx, ny);
                break;
            }
            case 'Q': {
                double qx = ox + number(), qy = oy + number(), nx = ox + number(), ny = oy + number();
                quad(qx, qy, nx, ny);
                break;
            }
            case 'T': {
                double qx = previous == 'Q' ? 2 * x - lastControlX : x, qy = previous == 'Q' ? 2 * y - lastControlY : y;
                double nx = ox + number(), ny = oy + number();
                quad(qx, qy, nx, ny);
                break;
            }
            case 'A': {
                double rx = number(), ry = number(), rotation = number();
                boolean large = flag(), sweep = flag();
                double nx = ox + number(), ny = oy + number();
                arc(rx, ry, rotation, large, sweep, nx, ny);
                previous = 'A';
                break;
            }
            default:
                throw new IllegalArgumentException("unknown command " + command);
        }
    }

    private void cubic(double x1, double y1, double x2, double y2, double nx, double ny) {
        sink.cubicTo((float) x1, (float) y1, (float) x2, (float) y2, (float) nx, (float) ny);
        lastControlX = x2; lastControlY = y2;
        x = nx; y = ny;
        previous = 'C';
    }

    private void quad(double qx, double qy, double nx, double ny) {
        cubic0(x + 2.0 / 3 * (qx - x), y + 2.0 / 3 * (qy - y), nx + 2.0 / 3 * (qx - nx), ny + 2.0 / 3 * (qy - ny), nx, ny);
        lastControlX = qx; lastControlY = qy;
        previous = 'Q';
    }

    private void cubic0(double x1, double y1, double x2, double y2, double nx, double ny) {
        sink.cubicTo((float) x1, (float) y1, (float) x2, (float) y2, (float) nx, (float) ny);
        x = nx; y = ny;
    }

    /** SVG's endpoint arc (implementation notes F.6.5), as cubic curves of at most a quarter turn each. */
    private void arc(double rx, double ry, double rotationDegrees, boolean large, boolean sweep, double nx, double ny) {
        if (x == nx && y == ny) return;
        rx = Math.abs(rx); ry = Math.abs(ry);
        if (rx == 0 || ry == 0) { sink.lineTo((float) nx, (float) ny); x = nx; y = ny; return; }
        double phi = Math.toRadians(rotationDegrees % 360), cos = Math.cos(phi), sin = Math.sin(phi);
        double dx = (x - nx) / 2, dy = (y - ny) / 2;
        double x1 = cos * dx + sin * dy, y1 = -sin * dx + cos * dy;
        double lambda = x1 * x1 / (rx * rx) + y1 * y1 / (ry * ry);
        if (lambda > 1) { double root = Math.sqrt(lambda); rx *= root; ry *= root; }
        double numerator = rx * rx * ry * ry - rx * rx * y1 * y1 - ry * ry * x1 * x1;
        double denominator = rx * rx * y1 * y1 + ry * ry * x1 * x1;
        double factor = denominator == 0 ? 0 : Math.sqrt(Math.max(0, numerator / denominator));
        if (large == sweep) factor = -factor;
        double cxp = factor * rx * y1 / ry, cyp = -factor * ry * x1 / rx;
        double cx = cos * cxp - sin * cyp + (x + nx) / 2, cy = sin * cxp + cos * cyp + (y + ny) / 2;
        double start = angle(1, 0, (x1 - cxp) / rx, (y1 - cyp) / ry);
        double sweepAngle = angle((x1 - cxp) / rx, (y1 - cyp) / ry, (-x1 - cxp) / rx, (-y1 - cyp) / ry);
        if (!sweep && sweepAngle > 0) sweepAngle -= 2 * Math.PI;
        else if (sweep && sweepAngle < 0) sweepAngle += 2 * Math.PI;
        int pieces = Math.max(1, (int) Math.ceil(Math.abs(sweepAngle) / (Math.PI / 2) - 1e-9));
        double step = sweepAngle / pieces, k = 4.0 / 3 * Math.tan(step / 4);
        double a = start;
        for (int i = 0; i < pieces; i++) {
            double b = a + step;
            double cosA = Math.cos(a), sinA = Math.sin(a), cosB = Math.cos(b), sinB = Math.sin(b);
            double e1x = cosA - k * sinA, e1y = sinA + k * cosA, e2x = cosB + k * sinB, e2y = sinB - k * cosB;
            cubic0(cx + rx * e1x * cos - ry * e1y * sin, cy + rx * e1x * sin + ry * e1y * cos,
                cx + rx * e2x * cos - ry * e2y * sin, cy + rx * e2x * sin + ry * e2y * cos,
                i == pieces - 1 ? nx : cx + rx * cosB * cos - ry * sinB * sin, i == pieces - 1 ? ny : cy + rx * cosB * sin + ry * sinB * cos);
            a = b;
        }
        x = nx; y = ny;
    }

    private static double angle(double ux, double uy, double vx, double vy) {
        double dot = ux * vx + uy * vy, length = Math.sqrt(ux * ux + uy * uy) * Math.sqrt(vx * vx + vy * vy);
        double value = Math.acos(Math.max(-1, Math.min(1, dot / length)));
        return ux * vy - uy * vx < 0 ? -value : value;
    }

    private void skipSeparators() {
        while (at < data.length() && (data.charAt(at) == ' ' || data.charAt(at) == ',' || data.charAt(at) == '\n' || data.charAt(at) == '\t' || data.charAt(at) == '\r')) at++;
    }

    private boolean flag() {
        skipSeparators();
        if (at >= data.length()) throw new IllegalArgumentException("flag missing");
        char c = data.charAt(at++);
        if (c != '0' && c != '1') throw new IllegalArgumentException("bad flag at " + (at - 1));
        return c == '1';
    }

    private double number() {
        skipSeparators();
        int begin = at;
        if (at < data.length() && (data.charAt(at) == '-' || data.charAt(at) == '+')) at++;
        boolean dot = false, digits = false;
        while (at < data.length()) {
            char c = data.charAt(at);
            if (c >= '0' && c <= '9') { digits = true; at++; }
            else if (c == '.' && !dot) { dot = true; at++; }
            else break;
        }
        if (digits && at < data.length() && (data.charAt(at) == 'e' || data.charAt(at) == 'E')) {
            int save = at++;
            if (at < data.length() && (data.charAt(at) == '-' || data.charAt(at) == '+')) at++;
            int exponent = at;
            while (at < data.length() && data.charAt(at) >= '0' && data.charAt(at) <= '9') at++;
            if (at == exponent) at = save;
        }
        if (!digits) throw new IllegalArgumentException("number expected at " + begin);
        return Double.parseDouble(data.substring(begin, at));
    }
}
