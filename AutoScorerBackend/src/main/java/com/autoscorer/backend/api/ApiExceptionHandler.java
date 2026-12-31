package com.autoscorer.backend.api;

import com.autoscorer.backend.api.ApiModels.Problem;
import com.autoscorer.backend.service.ApiException;
import jakarta.servlet.DispatcherType;
import org.springframework.beans.TypeMismatchException;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.validation.FieldError;
import org.springframework.web.ErrorResponse;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.ServletWebRequest;
import org.springframework.web.context.request.WebRequest;
import org.springframework.web.servlet.mvc.method.annotation.ResponseEntityExceptionHandler;
import org.springframework.web.util.DisconnectedClientHelper;

import java.io.IOException;

/**
 * Renders every error as an {@code application/problem+json} {@link Problem}.
 * Spring MVC's own exceptions keep the status Spring chose (404, 405, 406, 415, ...);
 * only unexpected exceptions become a 500.
 */
@RestControllerAdvice
public class ApiExceptionHandler extends ResponseEntityExceptionHandler {
    private static final String INTERNAL_ERROR_DETAIL = "The request could not be completed";

    @ExceptionHandler(ApiException.class)
    ResponseEntity<Object> handleApiException(ApiException exception, WebRequest request) {
        return respond(exception, exception.status(), exception.code(),
                exception.getMessage(), new HttpHeaders(), request);
    }

    /**
     * A client that closes the event stream makes the container report the failed write as an
     * {@link IOException} on the async dispatch of the streaming request. The response cannot
     * be used any more and the server is not at fault, so nothing is answered or logged as an
     * error. The decision uses the dispatch type and Spring's checks, not the exception message,
     * because the operating system's text for an aborted connection differs by platform and
     * language.
     */
    @ExceptionHandler(IOException.class)
    ResponseEntity<Object> handleIoException(IOException exception, WebRequest request) {
        if (DisconnectedClientHelper.isClientDisconnectedException(exception)
                || isAsyncDispatch(request)) {
            logger.debug("Client disconnected: " + exception);
            return null;
        }
        return handleUnexpected(exception, request);
    }

    @ExceptionHandler(Exception.class)
    ResponseEntity<Object> handleUnexpected(Exception exception, WebRequest request) {
        return respond(exception, HttpStatus.INTERNAL_SERVER_ERROR, "internal_error",
                INTERNAL_ERROR_DETAIL, new HttpHeaders(), request);
    }

    @Override
    protected ResponseEntity<Object> handleMethodArgumentNotValid(
            MethodArgumentNotValidException exception,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {
        FieldError fieldError = exception.getBindingResult().getFieldErrors().stream()
                .findFirst().orElse(null);
        String detail = fieldError == null
                ? "Request body does not satisfy the API contract"
                : fieldError.getField() + " " + fieldError.getDefaultMessage();
        return respond(exception, HttpStatus.UNPROCESSABLE_ENTITY, "validation_error",
                detail, headers, request);
    }

    @Override
    protected ResponseEntity<Object> handleHttpMessageNotReadable(
            HttpMessageNotReadableException exception,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {
        return respond(exception, status, "malformed_request",
                "Request body is missing or malformed", headers, request);
    }

    @Override
    protected ResponseEntity<Object> handleTypeMismatch(
            TypeMismatchException exception,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {
        return respond(exception, status, "invalid_parameter",
                "Request parameter or path value has an invalid format", headers, request);
    }

    /**
     * Common exit for every error response, including the Spring MVC exceptions that have
     * no dedicated handler above. Stack traces are logged only for server errors.
     */
    @Override
    protected ResponseEntity<Object> handleExceptionInternal(
            Exception exception,
            Object body,
            HttpHeaders headers,
            HttpStatusCode status,
            WebRequest request) {
        Problem problem = body instanceof Problem provided
                ? provided
                : problem(status, errorCode(status), defaultDetail(exception, status), request);
        if (status.is5xxServerError()) {
            if (exception instanceof ApiException) {
                // A deliberate refusal, such as a full event stream, is not an unexpected failure.
                logger.warn("API error " + status.value() + " for " + problem.instance()
                        + ": " + exception.getMessage());
            } else {
                logger.error("Unhandled API error for " + problem.instance(), exception);
            }
        }
        HttpHeaders problemHeaders = new HttpHeaders();
        problemHeaders.addAll(headers);
        problemHeaders.setContentType(MediaType.APPLICATION_PROBLEM_JSON);
        return super.handleExceptionInternal(exception, problem, problemHeaders, status, request);
    }

    private ResponseEntity<Object> respond(
            Exception exception,
            HttpStatusCode status,
            String errorCode,
            String detail,
            HttpHeaders headers,
            WebRequest request) {
        return handleExceptionInternal(
                exception, problem(status, errorCode, detail, request), headers, status, request);
    }

    private static Problem problem(
            HttpStatusCode status,
            String errorCode,
            String detail,
            WebRequest request) {
        HttpStatus resolved = HttpStatus.resolve(status.value());
        return new Problem(
                "about:blank",
                resolved == null ? "Error" : resolved.getReasonPhrase(),
                status.value(),
                detail,
                request instanceof ServletWebRequest servletRequest
                        ? servletRequest.getRequest().getRequestURI()
                        : null,
                errorCode);
    }

    private static boolean isAsyncDispatch(WebRequest request) {
        return request instanceof ServletWebRequest servletRequest
                && servletRequest.getRequest().getDispatcherType() == DispatcherType.ASYNC;
    }

    private static String errorCode(HttpStatusCode status) {
        return switch (status.value()) {
            case 404 -> "not_found";
            case 405 -> "method_not_allowed";
            case 406 -> "not_acceptable";
            case 415 -> "unsupported_media_type";
            default -> status.is5xxServerError() ? "internal_error" : "bad_request";
        };
    }

    private static String defaultDetail(Exception exception, HttpStatusCode status) {
        if (status.is5xxServerError()) {
            return INTERNAL_ERROR_DETAIL;
        }
        if (status.value() == 404) {
            return "No endpoint exists at this path";
        }
        if (exception instanceof ErrorResponse errorResponse
                && errorResponse.getBody().getDetail() != null) {
            return errorResponse.getBody().getDetail();
        }
        return "The request could not be processed";
    }
}
