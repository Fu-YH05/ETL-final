import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * Cluster-mode launcher used for the recorded v3-cluster-5x experiment.
 * It runs on a Spark worker (Java 17), downloads the Python driver and
 * dependencies from the experiment's host HTTP server, then starts python3.
 * Build with: javac --release 17 -d classes RunPython.java
 */
public class RunPython {
    static final String FILES = System.getProperty("federation.files", "http://host.docker.internal:8766/");
    static final String DIAG = System.getProperty("federation.diag", "http://host.docker.internal:8765/diag");

    static void diag(String message) {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(DIAG).openConnection();
            c.setDoOutput(true); c.setRequestMethod("POST");
            c.getOutputStream().write(message.getBytes(StandardCharsets.UTF_8));
            c.getInputStream().close();
        } catch (Throwable ignored) {}
    }

    static void download(String name) throws IOException {
        HttpURLConnection c = (HttpURLConnection) new URL(FILES + name).openConnection();
        c.setConnectTimeout(15000); c.setReadTimeout(120000);
        try (InputStream in = c.getInputStream(); OutputStream out = new FileOutputStream(name)) {
            in.transferTo(out);
        }
        diag("DOWNLOADED " + name + " bytes=" + new File(name).length());
    }

    static void unzip(String archive, File target) throws IOException {
        target.mkdirs();
        try (ZipInputStream in = new ZipInputStream(new FileInputStream(archive))) {
            ZipEntry entry;
            while ((entry = in.getNextEntry()) != null) {
                File out = new File(target, entry.getName());
                if (entry.isDirectory()) { out.mkdirs(); continue; }
                out.getParentFile().mkdirs();
                try (OutputStream os = new FileOutputStream(out)) { in.transferTo(os); }
            }
        }
    }

    public static void main(String[] args) {
        try {
            download("cluster_driver.py");
            download("pyfiles.zip");
            download("native.zip");
            unzip("native.zip", new File("native"));
            diag("cwd=" + new File(".").getAbsolutePath());
            ProcessBuilder pb = new ProcessBuilder("python3", "cluster_driver.py");
            Map<String, String> env = pb.environment();
            env.put("PYTHONPATH", "native:pyfiles.zip:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip");
            env.put("SPARK_HOME", "/opt/spark");
            env.put("PYTHONUNBUFFERED", "1");
            pb.redirectErrorStream(true);
            Process process = pb.start();
            byte[] buf = new byte[4096]; int n;
            while ((n = process.getInputStream().read(buf)) >= 0) {
                diag(new String(buf, 0, n, StandardCharsets.UTF_8));
            }
            int code = process.waitFor();
            diag("PYTHON_EXIT=" + code);
            if (code != 0) System.exit(code);
        } catch (Throwable t) {
            StringWriter sw = new StringWriter(); t.printStackTrace(new PrintWriter(sw)); diag("JAVA_ERROR\n" + sw);
            System.exit(1);
        }
    }
}
