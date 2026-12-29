# Data Quality Rules

Implemented in `src/validation/` (stage 4.1, ADR-018). The validation reads the staging batch, decides which rows are valid and writes the others to `etl.rejected_records`. Records are never corrected.

## 1. Principles

| Principle | Meaning |
|-----------|---------|
| One code per record | A rejected row gets the first rule it breaks, so counts per code can be compared with the source of the errors. Order in a file: duplicate, missing value, bad date, bad format, conflicting key, then the rules of the file. |
| Valid evidence only | Relations are checked only against valid records. A period with FTE 0 does not turn the employee's attendance into hours violations. |
| Whole employee or nothing | An error in `employees` or `employment` excludes the employee from every file (C01). |
| Rejections are kept | Rows of earlier batches stay in `etl.rejected_records`. Repeating the validation replaces only the result of the current batch. |
| Quality gate | The run fails when more than `quality.max_rejected_share` (10 %, `config/parameters.yml`) of any file is rejected. The rejections stay stored as the explanation. |

## 2. Rules

| Code | Rule | Files |
|------|------|-------|
| D01 | Exact duplicate of an earlier row; the first one is kept | all |
| D02 | Same business key, different values; **all** versions rejected | all |
| D03 | Required value missing | all |
| D04 | Termination before the hire date | terminations |
| D05 | Impossible or unreadable date (accepted: `YYYY-MM-DD`, years 1900-2099) | all |
| D06 | Negative amount or hours | payroll, attendance, salary_history, budget |
| D07 | Reference to an unknown record, or to a rejected department, position or location | employment, salary_history, terminations, payroll, attendance, absences, budget |
| D08 | Employment periods overlap, leave a gap, or end before they start | employment |
| D09 | `gross_total` differs from the sum of components | payroll |
| D10 | Regular hours above 8 h x FTE of the day, or overtime above 4 h | attendance |
| D11 | Attendance on a working day covered by a valid absence | attendance |
| D12 | Absence ends before it starts | absences |
| D13 | Record dated outside the employment | payroll, attendance, absences, terminations |
| D14 | FTE other than 1.0, 0.75, 0.5 | employment |
| V01 | Wrong type or format other than a date (e.g. three decimal places) | all |
| V02 | Outside the source specification: enumeration, first of month, working day, grade 1-8, salary band, zero gross | per file |
| C01 | Valid row of an excluded employee; `reason` names the root cause (file, row, code) | employee files |

D01-D14 are the codes of the injected defects (`04_source_data_spec.md`, section 5). V01 and V02 cover errors the generator does not inject but the warehouse procedures refuse.

`calendar.csv` has no row rules: one missing day would silently remove facts, so a faulty calendar stops the load in `dwh.usp_load_dim_date`.

## 3. Results on the full data set with defects

`data/tmp_full_defects`, seed 42. Rejected rows per code equal `defect_log.csv` record by record (D02: 252 keys, two rows each).

| File | Rows | Rejected | Share | Own errors | C01 |
|------|------|----------|-------|------------|-----|
| employees | 1,609 | 58 | 3.6 % | D01 7, D03 6, D05 11 | 34 |
| employment | 2,844 | 111 | 3.9 % | D03 13, D07 6, D08 6, D14 9 | 77 |
| salary_history | 6,050 | 217 | 3.6 % | | 217 |
| terminations | 559 | 18 | 3.2 % | D04 1 | 17 |
| payroll | 55,019 | 3,889 | 7.1 % | D01 294, D02 504, D03 283, D06 297, D07 258, D09 279, D13 1 | 1,973 |
| attendance | 1,006,391 | 47,213 | 4.7 % | D06 4,966, D10 5,034, D11 144 | 37,069 |
| absences | 28,588 | 1,578 | 5.5 % | D01 123, D05 136, D07 130, D12 130 | 1,059 |

51 of 1,602 employees are excluded. Clean data (`tmp_full_clean`, `tmp_full_0930`) give 0 rejections.

## 4. What rejections do to the results

Rejected rows are missing from the warehouse, while the budget stays complete. With the injected defects gross pay is **5.9 % lower** than in the clean data (442,915,511.09 instead of 470,712,196.91 PLN), which would look like an underspend. Therefore the working database `HRPayrollDW`, used by Power BI and the analysis, is loaded from clean data; the defect data set is loaded into the test database to prove the validation (ADR-018).

A rejected termination (D04) removes the leaver from the turnover, but not from the headcount history: the employment period still ends on the real date.

An employee who was valid in an earlier load and is rejected now is removed from the warehouse together with the facts, and returns when a later extract is correct (ADR-019).

## 5. Useful queries

```sql
-- Rejections of the last validated batch
SELECT table_name, rule_code, COUNT(*) AS rejected_rows
FROM etl.rejected_records WHERE load_run_id = (SELECT MAX(load_run_id) FROM etl.rejected_records)
GROUP BY table_name, rule_code ORDER BY table_name, rule_code;

-- Root causes only, with the raw row
SELECT TOP (20) table_name, source_row, rule_code, reason, row_payload
FROM etl.rejected_records WHERE rule_code <> 'C01' ORDER BY load_run_id DESC, table_name, source_row;
```
