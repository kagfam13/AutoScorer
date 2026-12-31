package com.autoscorer.backend.config;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.SerializationFeature;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.web.servlet.config.annotation.CorsRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.transaction.PlatformTransactionManager;
import org.sqlite.SQLiteConfig;
import org.sqlite.SQLiteDataSource;

import javax.sql.DataSource;
import java.nio.file.Path;

@Configuration
public class BackendConfiguration {
    @Bean
    DataSource dataSource(@Value("${autoscorer.database-path:}") String configuredPath) {
        String databasePath = configuredPath.isBlank()
                ? defaultDatabasePath()
                : configuredPath;
        Path path = Path.of(databasePath).toAbsolutePath();
        try {
            Path parent = path.getParent();
            if (parent != null) {
                java.nio.file.Files.createDirectories(parent);
            }
        } catch (java.io.IOException exception) {
            throw new IllegalStateException("Could not create database directory", exception);
        }

        return sqliteDataSource(path);
    }

    /**
     * SQLite is not pooled here, so every setting must be applied when a connection is
     * opened; executing PRAGMA statements once would only affect a single connection.
     */
    public static SQLiteDataSource sqliteDataSource(Path path) {
        SQLiteConfig config = new SQLiteConfig();
        config.enforceForeignKeys(true);
        config.setBusyTimeout(5000);
        config.setJournalMode(SQLiteConfig.JournalMode.WAL);
        config.setSynchronous(SQLiteConfig.SynchronousMode.NORMAL);
        // The services serialize writers with synchronized methods that run inside Spring's
        // transaction, so a deferred transaction can start on a stale snapshot and fail with
        // SQLITE_BUSY. Taking the write lock at BEGIN makes a competing writer wait and then
        // see the committed state, which turns a duplicate command into a 409.
        config.setTransactionMode(SQLiteConfig.TransactionMode.IMMEDIATE);

        SQLiteDataSource dataSource = new SQLiteDataSource(config);
        dataSource.setUrl("jdbc:sqlite:" + path);
        return dataSource;
    }

    @Bean
    JdbcTemplate jdbcTemplate(DataSource dataSource) {
        return new JdbcTemplate(dataSource);
    }

    @Bean
    PlatformTransactionManager transactionManager(DataSource dataSource) {
        return new DataSourceTransactionManager(dataSource);
    }

    @Bean
    ObjectMapper objectMapper() {
        return new ObjectMapper()
                .findAndRegisterModules()
                .disable(SerializationFeature.WRITE_DATES_AS_TIMESTAMPS)
                .enable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES);
    }

    @Bean
    WebMvcConfigurer localFrontendCors() {
        return new WebMvcConfigurer() {
            @Override
            public void addCorsMappings(CorsRegistry registry) {
                registry.addMapping("/api/**")
                        .allowedOrigins(
                                "http://127.0.0.1:4200",
                                "http://localhost:4200")
                        .allowedMethods("GET", "POST", "OPTIONS")
                        // EventSource sends Last-Event-ID when it reconnects, which makes a
                        // cross-origin request preflighted even though the stream ignores it.
                        .allowedHeaders("Content-Type", "Last-Event-ID");
            }
        };
    }

    private static String defaultDatabasePath() {
        String localAppData = System.getenv("LOCALAPPDATA");
        Path base = localAppData == null || localAppData.isBlank()
                ? Path.of(System.getProperty("user.home"))
                : Path.of(localAppData);
        return base.resolve("AutoScorer").resolve("Backend")
                .resolve("autoscorer.sqlite3").toString();
    }
}
