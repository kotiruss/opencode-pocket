package com.opencode.pocket;

class ApiException extends Exception {
    final int status;

    ApiException(int status, String message) {
        super(message);
        this.status = status;
    }
}
