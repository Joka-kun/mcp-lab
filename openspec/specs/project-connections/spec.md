# Project Connections Specification

## Purpose

Connects arbitrary Git repositories to local workflows and remote GitHub inspection without changing source checkouts or requiring MCP Lab-owned project files.

## Requirements


### Requirement: Explicit Git project connections

MCP Lab SHALL support Local, GitHub and Hybrid attachments, including projects with no MCP Lab files.

#### Scenario: Attach a local Git repository

- **WHEN** an operator attaches an absolute path to a local Git root
- **THEN** MCP Lab records a local project without contacting a remote or changing the checkout
- **AND** the current workflow can run from that project ID

#### Scenario: Inspect a GitHub repository without a checkout

- **WHEN** an operator explicitly requests GitHub data for an attached owner and repository
- **THEN** MCP Lab returns bounded remote metadata without creating a checkout

#### Scenario: Attach an existing checkout to GitHub

- **WHEN** its selected Git remote identifies the supplied GitHub repository
- **THEN** MCP Lab records a hybrid project and can start local work without a remote connection
- **AND** a changed or mismatched Git remote is rejected

#### Scenario: Open a previous state database

- **WHEN** MCP Lab opens an existing workspace registry
- **THEN** registered workspace IDs and paths remain usable after the project binding schema is added
