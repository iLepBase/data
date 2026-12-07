### Script name: Clean species names, correct common spelling and formatting issues, and retrieve higher taxonomic ranks.

### Date Created:2025-07-31

# Workflow:
# 1. Look up species in NCBI to obtain TaxIDs and classifications.
# 2. Look up species missing from NCBI in GBIF.
# 3. If superfamily is needed, look up each family in NCBI because GBIF does not provide superfamilies.
# 4. For species missing from GBIF, look up the genus in NCBI to retrieve higher taxonomic ranks.

# Clean the environment
rm(list = ls());gc()

# load packages
library(taxize)
library(openxlsx)
library(dplyr)
library(stringr)

## Before cleaning species names, sort and preview the list and filter special characters such as ".".
# Read the "input.name" column.
data1 <- read.xlsx("测试_标准.xlsx", sheet = "鳞翅目")
# data1 <- read.xlsx("测试_标准.xlsx", sheet = "植物")
# data1 <- read.xlsx("测试_标准.xlsx", sheet = "微生物")

data_splist <- unique(data1[,1]) # Remove duplicate names.


# 1. Look up names in NCBI ----------------------------------------------------------------
## Use NCBI first because later steps require molecular data.

# An NCBI API key speeds up lookups. Use your own key and omit spaces.
## Get an NCBI API key at https://ncbiinsights.ncbi.nlm.nih.gov/2017/11/02/new-api-keys-for-the-e-utilities/
## The rate limit is 3 requests per second without an API key and 10 with one.
options(ENTREZ_KEY=Sys.getenv("NCBI_API_KEY"))

ids_NCBI <- taxize::get_ids(data_splist, db = 'ncbi')

out_id <- data.frame(unlist(ids_NCBI)) # Extract NCBI TaxIDs for the species.
out_id <- na.omit(out_id) # Drop rows with missing TaxIDs (NA).
out_id <- data.frame(rownames(out_id),out_id[,1]) # Match the input species names to their TaxIDs.
out_id$rownames.out_id. <- gsub("ncbi.","", out_id$rownames.out_id.) # Remove the ncbi. prefix from the names.
colnames(out_id) <- c("input.name","ncbi.taxid")

# Save species without TaxIDs for lookup in other databases.
missing <- setdiff(data_splist, out_id$input.name)

classf <- taxize::classification(out_id$ncbi.taxid,db = 'ncbi') # Queries for 5,000 or more species can return HTTP 400 (Bad Request). Try another network connection if needed.
# save(classf,file = 'output/classf.Rdata')

## Taxonomic rank helper functions ----------------------------------------------------------

lineage <- function(x, rank0) {
  d0 <- paste0('NCBI.', rank0)
  for (i in seq_along(x)) {
    sub <- subset(x[[i]], rank == rank0, select = name)
    if (nrow(sub)) {
      d0 <- cbind(d0, sub)
      colnames(d0)[ncol(d0)] <- names(x)[i]
    }
  }
  d1 <- t(d0)
  d2 <- data.frame(rownames(d1), d1[, 1], stringsAsFactors = FALSE)
  d3 <- d2[-1, ]
  names(d3) <- c('ncbi.taxid', paste0('NCBI.', rank0))
  d3
}

## Return the complete lineage.
# NCBI uses Metazoa as the kingdom name for animals.
# Omit "superfamily" for groups such as plants that lack this rank.
lineage.all <- function(x) {
  # ranks <- c("kingdom","phylum","class","order",
  #            "superfamily","family","genus","species")
  ranks <- c("kingdom","phylum","class","order",
             "family","genus","species")
  lst <- lapply(ranks, function(r) lineage(x, r))
  Reduce(function(a, b) merge(a, b, by = "ncbi.taxid", all.x = TRUE),
         lst, init = out_id)
}

lineage_all <- lineage.all(classf)

# openxlsx::write.xlsx(lineage_all,'NCBI_family.xlsx',rowNames = F,colNames=T)

# 2. Look up unmatched names in GBIF -------------------------------------------------------
# GBIF does not require an API key.
# If prompted, choose the ACCEPTED match, usually the first option. Verify it on the GBIF website if needed.
# Example error from curl::curl_fetch_memory(x$url$url, handle = x$url$handle):
# Error in the HTTP2 framing layer [api.gbif.org]
# taxize uses HTTP/2 for GBIF API requests. Inconsistent HTTP/2 support on the server or intermediary devices can cause connection failures.
# If this error occurs, add curlopts = list(http_version = 2L).
ids_GBIF <- taxize::get_ids(missing, db = 'gbif', curlopts = list(http_version = 2L))

out_id2 <- data.frame(unlist(ids_GBIF)) # Extract GBIF IDs for the species.
out_id2 <- na.omit(out_id2) # Drop rows with missing GBIF IDs (NA).
out_id2 <- data.frame(rownames(out_id2),out_id2[,1]) # Match input species names to their GBIF IDs.
out_id2$rownames.out_id2. <- gsub("gbif.","", out_id2$rownames.out_id2.) # Remove the gbif. prefix from the names.
colnames(out_id2) <- c("input.name","gbifID") # Use a dot in the input.name column name.

# Save species without GBIF IDs.
missing2 <- setdiff(missing, out_id2$input.name)

# Rerun this step if an error occurs.
classf2 <- taxize::classification(out_id2$gbifID,db = 'gbif')
# save(classf,file = 'output/classf.Rdata')

### Taxonomic rank helper functions ---------------------------------------------------------
lineage2 <- function(x, rank0) {
  d0 <- paste0('GBIF.', rank0)
  for (i in seq_along(x)) {
    sub <- subset(x[[i]], rank == rank0, select = name)
    if (NROW(sub)) {
      d0 <- cbind(d0, sub)
      colnames(d0)[ncol(d0)] <- names(x)[i]
    }
  }
  d1 <- t(d0)
  d2 <- data.frame(gbifID = rownames(d1)[-1],
                   tmp    = d1[-1, 1],
                   stringsAsFactors = FALSE)
  names(d2)[2] <- paste0('GBIF.', rank0)
  d2
}

lineage.all2 <- function(x) {
  ranks <- c("kingdom","phylum","class","order",
             "family","genus","species")     # GBIF does not provide the superfamily rank.
  lst   <- lapply(ranks, function(r) lineage2(x, r))
  Reduce(function(a, b) merge(a, b, by = "gbifID", all.x = TRUE),
         lst, init = out_id2)
}

# Run the function.
lineage_all2 <- lineage.all2(classf2)
# openxlsx::write.xlsx(lineage_all2,'GBIF.xlsx',rowNames = F,colNames=T)


# 3. Optionally look up superfamilies in NCBI using the families returned by GBIF. -----------
# Extract family names from the GBIF results.
data1_family <- unique(lineage_all2$GBIF.family)
options(ENTREZ_KEY=Sys.getenv("NCBI_API_KEY"))

# If prompted with multiple matches, enter the number for the correct family and press Enter.
#  status  rank division scientificname commonname     uid genus species subsp modificationdate
# 1 active clade     bees     Anthophila       bees 3042114                     2025/02/27 00:00
# 2 active genus    moths     Anthophila             999306                     2011/04/04 00:00
ids_NCBI_family <- taxize::get_ids(data1_family, db = 'ncbi')

out_id3 <- data.frame(unlist(ids_NCBI_family)) # Extract NCBI TaxIDs for the families.
out_id3 <- na.omit(out_id3) # Drop rows with missing TaxIDs (NA).
out_id3 <- data.frame(rownames(out_id3),out_id3[,1]) # Match input family names to their TaxIDs.
out_id3$rownames.out_id3. <- gsub("ncbi.","", out_id3$rownames.out_id3.) # Remove the ncbi. prefix from the names.
colnames(out_id3) <- c("input.name","ncbi.taxid")

# Save names without TaxIDs for lookup in other databases.
missing3 <- setdiff(data1_family, out_id3$input.name)

classf3 <- taxize::classification(out_id3$ncbi.taxid,db = 'ncbi') # Queries for 5,000 or more names can return HTTP 400 (Bad Request). Try another network connection if needed.
# save(classf,file = 'output/classf.Rdata')

### Taxonomic rank helper functions ---------------------------------------------------------
lineage3 <- function(x, rank0) {
  d0 <- paste0('NCBI.', rank0)
  for (i in seq_along(x)) {
    sub <- subset(x[[i]], rank == rank0, select = name)
    if (NROW(sub)) {
      d0 <- cbind(d0, sub)
      colnames(d0)[ncol(d0)] <- names(x)[i]
    }
  }
  d1 <- t(d0)
  d2 <- data.frame(ncbi.taxid = rownames(d1)[-1],
                   tmp        = d1[-1, 1],
                   stringsAsFactors = FALSE)
  names(d2)[2] <- paste0('NCBI.', rank0)
  d2
}

lineage.all3 <- function(x) {
  ranks <- c("kingdom","phylum","class","order",
             "superfamily","family")   # The lineage stops at family and omits genus and species.
  lst   <- lapply(ranks, function(r) lineage3(x, r))
  Reduce(function(a, b) merge(a, b, by = "ncbi.taxid", all.x = TRUE),
         lst, init = out_id3)
}

# Run the function.
lineage_all3 <- lineage.all3(classf3)

# Add GBIF.superfamily to lineage_all2 by matching NCBI.family from lineage_all3 to GBIF.family.
lineage_missing <- lineage_all2 %>%
  left_join(lineage_all3 %>% select(NCBI.family, NCBI.superfamily) %>%
      rename(GBIF.family = NCBI.family),by = "GBIF.family") # Rename NCBI.family to GBIF.family for the join.

# Move NCBI.superfamily ahead of GBIF.family.
lineage_missing <- lineage_missing %>%
  relocate(NCBI.superfamily, .before = ncol(.) - 3)
# openxlsx::write.xlsx(lineage_missing,'missing.xlsx',rowNames = F,colNames=T)

ncbi_part <- lineage_all %>%
  transmute(
    input.name = input.name,
    kingdom    = NCBI.kingdom,
    phylum     = NCBI.phylum,
    class      = NCBI.class,
    order      = NCBI.order,
    superfamily= NCBI.superfamily,
    family     = NCBI.family,
    genus      = NCBI.genus,
    species    = NCBI.species,
    source     = "NCBI"
  )

gbif_part <- lineage_missing %>%
  transmute(
    input.name = input.name,
    kingdom    = GBIF.kingdom,
    phylum     = GBIF.phylum,
    class      = GBIF.class,
    order      = GBIF.order,
    superfamily= NCBI.superfamily,
    family     = GBIF.family,
    genus      = GBIF.genus,
    species    = GBIF.species,
    source     = "GBIF"
  )

combined <- bind_rows(ncbi_part, gbif_part)

# 4. Look up higher ranks in NCBI by genus for names missing from both databases. -----------
# missing3 <- missing
missing3_df <- tibble(
  species = missing3,
  input.name   = word(missing3, 1)   # Take the first word as the genus name.
)

missingdata <- unique(missing3_df) # Remove duplicates.

options(ENTREZ_KEY=Sys.getenv("NCBI_API_KEY"))

# If a name matches taxa at multiple ranks, select the result for the intended taxonomic group.
ids_miss <- taxize::get_ids(missingdata$input.name, db = 'ncbi')

out_id4 <- data.frame(unlist(ids_miss)) # Extract NCBI TaxIDs for the genera.
out_id4 <- na.omit(out_id4) # Drop rows with missing TaxIDs (NA).
out_id4 <- data.frame(rownames(out_id4),out_id4[,1]) # Match the input genus names to their TaxIDs.
out_id4$rownames.out_id4. <- gsub("ncbi.","", out_id4$rownames.out_id4.) # Remove the ncbi. prefix from the names.
colnames(out_id4) <- c("input.name","ncbi.taxid")

# Save names without TaxIDs.
## Avoid automated GBIF lookups here because names can match unrelated taxa, including taxa in other kingdoms.
# If only a few names remain, look them up manually in GBIF.
missing4 <- setdiff(missingdata$input.name, out_id4$input.name)

classf4 <- taxize::classification(out_id4$ncbi.taxid,db = 'ncbi')
# save(classf,file = 'output/classf.Rdata')

### Taxonomic rank helper functions ---------------------------------------------------------
lineage4 <- function(x, rank0) {
  d0 <- paste0('NCBI.', rank0)
  for (i in seq_along(x)) {
    sub <- subset(x[[i]], rank == rank0, select = name)
    if (NROW(sub)) {
      d0 <- cbind(d0, sub)
      colnames(d0)[ncol(d0)] <- names(x)[i]
    }
  }
  d1 <- t(d0)
  d2 <- data.frame(ncbi.taxid = rownames(d1)[-1],
                   tmp        = d1[-1, 1],
                   stringsAsFactors = FALSE)
  names(d2)[2] <- paste0('NCBI.', rank0)
  d2
}


lineage.all4 <- function(x) {
  ranks <- c("kingdom","phylum","class","order",
             "superfamily","family","genus")
  lst   <- lapply(ranks, function(r) lineage4(x, r))
  Reduce(function(a, b) merge(a, b, by = "ncbi.taxid", all.x = TRUE),
         lst, init = out_id4)
}

# Run the function.
lineage_all4 <- lineage.all4(classf4)

# Join the results back to the input.
missing3_combined <- missing3_df %>%
  left_join(lineage_all4,
            by = c("input.name" = "NCBI.genus"))
# openxlsx::write.xlsx(lineage_all4,'NCBI_genus.xlsx',rowNames = F,colNames=T)

