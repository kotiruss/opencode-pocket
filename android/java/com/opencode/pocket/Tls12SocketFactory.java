package com.opencode.pocket;

import java.io.IOException;
import java.net.InetAddress;
import java.net.Socket;

import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

/**
 * On old Android releases TLS 1.2 may be supported but disabled by default.
 * This wrapper enables it when available; otherwise it behaves like the delegate.
 */
final class Tls12SocketFactory extends SSLSocketFactory {
    private final SSLSocketFactory delegate;

    Tls12SocketFactory(SSLSocketFactory delegate) {
        this.delegate = delegate;
    }

    private Socket enable(Socket socket) {
        if (socket instanceof SSLSocket) {
            SSLSocket ssl = (SSLSocket) socket;
            try {
                boolean supported = false;
                String[] supportedProtocols = ssl.getSupportedProtocols();
                if (supportedProtocols != null) {
                    for (int i = 0; i < supportedProtocols.length; i++) {
                        if ("TLSv1.2".equals(supportedProtocols[i])) {
                            supported = true;
                            break;
                        }
                    }
                }
                if (supported) {
                    String[] current = ssl.getEnabledProtocols();
                    boolean enabled = false;
                    if (current != null) {
                        for (int i = 0; i < current.length; i++) {
                            if ("TLSv1.2".equals(current[i])) {
                                enabled = true;
                                break;
                            }
                        }
                    }
                    if (!enabled) {
                        int n = current == null ? 0 : current.length;
                        String[] wanted = new String[n + 1];
                        if (current != null) {
                            System.arraycopy(current, 0, wanted, 0, n);
                        }
                        wanted[n] = "TLSv1.2";
                        ssl.setEnabledProtocols(wanted);
                    }
                }
            } catch (Throwable ignored) {
                // Best effort only.
            }
        }
        return socket;
    }

    @Override
    public String[] getDefaultCipherSuites() {
        return delegate.getDefaultCipherSuites();
    }

    @Override
    public String[] getSupportedCipherSuites() {
        return delegate.getSupportedCipherSuites();
    }

    @Override
    public Socket createSocket() throws IOException {
        return enable(delegate.createSocket());
    }

    @Override
    public Socket createSocket(Socket s, String host, int port, boolean autoClose) throws IOException {
        return enable(delegate.createSocket(s, host, port, autoClose));
    }

    @Override
    public Socket createSocket(String host, int port) throws IOException {
        return enable(delegate.createSocket(host, port));
    }

    @Override
    public Socket createSocket(String host, int port, InetAddress localHost, int localPort) throws IOException {
        return enable(delegate.createSocket(host, port, localHost, localPort));
    }

    @Override
    public Socket createSocket(InetAddress host, int port) throws IOException {
        return enable(delegate.createSocket(host, port));
    }

    @Override
    public Socket createSocket(InetAddress address, int port, InetAddress localAddress, int localPort) throws IOException {
        return enable(delegate.createSocket(address, port, localAddress, localPort));
    }
}
