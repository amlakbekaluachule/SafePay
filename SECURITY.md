# Security Policy

## Reporting a vulnerability

Please report security issues privately through GitHub Security Advisories
("Report a vulnerability" under the Security tab) rather than opening a
public issue. Include reproduction steps and impact. Reports are reviewed
as quickly as possible, and credit is given to reporters who want it.

## Supported versions

The latest release on the `main` branch is supported with security fixes.

## Scope

Demo accounts on the live demo site are stored only in the visitor's own
browser and are not a production authentication system. Production
deployments should use the backend authentication described in the README
and keep secrets in environment variables, never in the repository.
