package com.autoscorer.backend.api;

import com.autoscorer.backend.api.ApiModels.Problem;
import com.autoscorer.backend.service.ApiException;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.converter.HttpMessageNotReadableException;
import org.springframework.validation.FieldError;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;

@RestControllerAdvice
public class ApiExceptionHandler {
    private static final Logger logger = LoggerFactory.getLogger(ApiExceptionHandler.class);

    @ExceptionHandler(ApiException.class)
    ResponseEntity<Problem> handleApiException(
            ApiException exception,
            HttpServletRequest request) {
        return problem(exception.status(), exception.code(), exception.getMessage(), request);
    }

    @ExceptionHandler(MethodArgumentNotValidException.class)
    ResponseEntity<Problem> handleValidation(
            MethodArgumentNotValidException exception,
            HttpServletRequest request) {
        FieldError fieldError = exception.getBindingResult().getFieldErrors().stream()
                .findFirst().orElse(null);
        String detail = fieldError == null
                ? "Request body does not satisfy the API contract"
                : fieldError.getField() + " " + fieldError.getDefaultMessage();
        return problem(HttpStatus.UNPROCESSABLE_ENTITY, "validation_error", detail, request);
    }

    @ExceptionHandler(HttpMessageNotReadableException.class)
    ResponseEntity<Problem> handleUnreadableBody(
            HttpMessageNotReadableException exception,
            HttpServletRequest request) {
        return problem(HttpStatus.BAD_REQUEST, "malformed_request",
                "Request body is missing or malformed", request);
    }

    @ExceptionHandler(MethodArgumentTypeMismatchException.class)
    ResponseEntity<Problem> handleTypeMismatch(
            MethodArgumentTypeMismatchException exception,
            HttpServletRequest request) {
        return problem(HttpStatus.BAD_REQUEST, "invalid_parameter",
                "Request parameter or path value has an invalid format", request);
    }

    @ExceptionHandler(Exception.class)
    ResponseEntity<Problem> handleUnexpected(
            Exception exception,
            HttpServletRequest request) {
        logger.error("Unhandled API error for {}", request.getRequestURI(), exception);
        return problem(HttpStatus.INTERNAL_SERVER_ERROR, "internal_error",
                "The request could not be completed", request);
    }

    private ResponseEntity<Problem> problem(
            HttpStatus status,
            String code,
            String detail,
            HttpServletRequest request) {
        Problem body = new Problem(
                "about:blank",
                status.getReasonPhrase(),
                status.value(),
                detail,
                request.getRequestURI(),
                code);
        return ResponseEntity.status(status)
                .header("Content-Type", "application/problem+json")
                .body(body);
    }
}
