#!/usr/bin/env python3
import os
import sys
import asyncio
import aiohttp
from datetime import datetime
import re
import bibtexparser
from bibtexparser.bwriter import BibTexWriter
from bibtexparser.bparser import BibTexParser
from bibtexparser.bibdatabase import BibDatabase

# Optional: only used to look up a missing publication month.
ads_token = os.environ.get("ADS_API_TOKEN", "")

def get_protected_fields_by_type(entry_type):
    """Get protected fields based on BibTeX entry type."""
    # Default protected fields for all types
    base_protected = {'abstract', 'note', 'keywords', 'url', 'doi', 'isbn'}
    
    # Type-specific protected fields
    type_specific_protected = {
        'article': base_protected,
        'inproceedings': base_protected,
        'book': base_protected,
        'inbook': base_protected,
        'incollection': base_protected,
        'proceedings': base_protected,
        'phdthesis': base_protected | {"year", "month", "day", "type"}, # since the arxiv date is not the same as the actual submission date
        'mastersthesis': base_protected | {"year", "month", "day", "type"}, # since the arxiv date is not the same as the actual submission date
        'techreport': base_protected,
        'manual': base_protected,
        'misc': base_protected,
        'unpublished': base_protected
    }
    
    # Normalize entry type (case insensitive)
    entry_type_lower = entry_type.lower() if entry_type else 'misc'
    
    # Return specific protected fields for the type, or base protected fields if type not found
    return type_specific_protected.get(entry_type_lower, base_protected)

def convert_math_delimiters(text):
    r"""Convert LaTeX math delimiters from $ $ to \( \) for web compatibility."""
    if not isinstance(text, str):
        return text
    
    # Pattern to match $ ... $ but avoid already converted \( ... \) and \[ ... \]
    # Also avoid matching escaped \$ 
    pattern = r'(?<!\\)\$(?!\$)([^$]+?)(?<!\\)\$(?!\$)'
    
    def replace_match(match):
        math_content = match.group(1)
        return f'\\({math_content}\\)'
    
    # Replace single $ delimiters
    converted = re.sub(pattern, replace_match, text)
    
    return converted

def convert_math_in_entry(entry):
    """Convert math delimiters in all fields of a BibTeX entry."""
    converted_entry = {}
    for key, value in entry.items():
        converted_entry[key] = convert_math_delimiters(value)
    return converted_entry

def convert_math_in_database(db):
    """Convert math delimiters in all entries of a BibTeX database."""
    converted_db = BibDatabase()
    converted_db.entries = [convert_math_in_entry(entry) for entry in db.entries]
    return converted_db

def parse_existing_bibtex(file_path):
    """Parse existing BibTeX file or return empty database."""
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            parser = BibTexParser()
            parser.expect_multiple_parse = True
            return bibtexparser.load(f, parser=parser)
    except FileNotFoundError:
        print(f"File {file_path} not found, creating new database")
        return BibDatabase()
    # Any other error propagates: continuing with an empty database would
    # overwrite the file and lose the hand-written entries.

def merge_entries(original_db, new_db):
    """Merge new entries with existing ones, preserving all original entries."""
    new_entries_dict = {entry['ID']: entry for entry in new_db.entries}
    merged_entries = []

    # Process all original entries first
    for entry in original_db.entries:
        key = entry['ID']
        if key in new_entries_dict:
            # Entry exists in both - merge with type-specific protection for certain fields
            merged_entry = entry.copy()
            new_entry = new_entries_dict[key]
            
            # Get protected fields based on the original entry's type
            # Use original entry type to preserve user's intended categorization
            original_entry_type = entry.get('ENTRYTYPE', 'misc')
            protected_fields = get_protected_fields_by_type(original_entry_type)
            
            print(f"Merging entry {key} (type: {original_entry_type})")
            print(f"Protected fields: {sorted(protected_fields)}")
            
            # Only update fields that aren't protected or don't exist in original
            for field, value in new_entry.items():
                if field not in protected_fields or field not in merged_entry:
                    if field not in merged_entry:
                        print(f"  Adding new field '{field}': {value}")
                    elif field not in protected_fields:
                        print(f"  Updating field '{field}': {merged_entry.get(field)} -> {value}")
                    merged_entry[field] = value
                else:
                    print(f"  Protecting field '{field}': keeping '{merged_entry[field]}'")
            
            merged_entries.append(merged_entry)
            del new_entries_dict[key]  # Remove from new dict since it's been processed
        else:
            # Entry exists only in original - keep it completely unchanged
            merged_entries.append(entry.copy())

    # Add completely new entries (those that exist only in InspireHEP results)
    merged_entries.extend(new_entries_dict.values())
    
    merged_db = BibDatabase()
    merged_db.entries = merged_entries
    return merged_db

async def get_pub_month_from_ads(session, doi: str, token: str) -> str:
    """Get publication month from ADS API using DOI."""
    headers = {"Authorization": f"Bearer {token}"}
    params = {"q": f"doi:{doi}", "fl": "pubdate", "rows": 1}
    url = "https://api.adsabs.harvard.edu/v1/search/query"

    try:
        async with session.get(url, headers=headers, params=params, timeout=10) as response:
            if response.status == 200:
                data = await response.json()
                docs = data.get("response", {}).get("docs", [])
                if docs:
                    pubdate = docs[0].get("pubdate", "")
                    if pubdate and "-" in pubdate:
                        parts = pubdate.split("-")
                        if len(parts) >= 2:
                            return parts[1].zfill(2)
    except asyncio.TimeoutError:
        print(f"ADS query timeout for DOI: {doi}")
    except Exception as e:
        print(f"ADS query failed for DOI {doi}: {e}")
    
    return ""

async def fetch_bibtex_with_metadata(session, query):
    """Fetch BibTeX entries from InspireHEP with additional metadata."""
    url = f"https://inspirehep.net/api/literature?q={query}&format=json&size=50"
    print(f"Fetching from: {url}")
    
    try:
        async with session.get(url, timeout=30) as response:
            if response.status != 200:
                print(f"Error fetching {query}: HTTP {response.status}")
                return BibDatabase(), []

            data = await response.json()
            total_hits = data.get('hits', {}).get('total', 0)
            
            if total_hits == 0:
                print(f"No results found for query: {query}")
                return BibDatabase(), []

            print(f"Found {total_hits} results")
            entries = data['hits']['hits']
            parser = BibTexParser()
            db = BibDatabase()
            raw_entries = []

            for i, entry_data in enumerate(entries):
                print(f"Processing entry {i+1}/{len(entries)}")
                
                try:
                    entry = entry_data['metadata']
                    bibtex_url = entry_data['links']['bibtex']
                    
                    # Extract InspireHEP ID
                    inspirehep_id = entry_data.get('id')
                    if inspirehep_id:
                        print(f"Found InspireHEP ID: {inspirehep_id}")
                    
                    # Get basic metadata
                    citation_count = entry.get('citation_count', 0)
                    
                    # Extract abstract - prefer arXiv, then use first available
                    abstract = ""
                    abstracts = entry.get('abstracts', [])
                    if abstracts:
                        # First try to find arXiv abstract
                        arxiv_abstract = None
                        for abs_entry in abstracts:
                            if abs_entry.get('source', '').lower() == 'arxiv':
                                arxiv_abstract = abs_entry.get('value', '')
                                break
                        
                        if arxiv_abstract:
                            abstract = arxiv_abstract
                        else:
                            # Use first available abstract
                            abstract = abstracts[0].get('value', '')

                    # Extract DOI
                    doi = None
                    dois = entry.get("dois", [])
                    if dois and isinstance(dois, list) and len(dois) > 0:
                        doi = dois[0].get("value")

                    # Extract publication date
                    publication_date = entry.get('preprint_date', '')
                    imprints = entry.get('imprints', [])
                    if imprints and len(imprints) > 0 and 'date' in imprints[0]:
                        publication_date = imprints[0]['date']

                    # Parse publication date
                    pub_year = ""
                    pub_month = ""
                    if publication_date:
                        try:
                            # Handle different date formats
                            if len(publication_date) == 4:  # Just year
                                pub_year = publication_date
                            else:
                                pub_dt = datetime.strptime(publication_date, "%Y-%m-%d")
                                pub_year = str(pub_dt.year)
                                pub_month = pub_dt.strftime("%m")
                        except ValueError:
                            try:
                                # Try alternative format
                                pub_dt = datetime.strptime(publication_date, "%Y-%m")
                                pub_year = str(pub_dt.year)
                                pub_month = pub_dt.strftime("%m")
                            except ValueError:
                                print(f"Could not parse date: {publication_date}")

                    # Get month from ADS if not available and DOI exists
                    if not pub_month and doi and ads_token:
                        pub_month = await get_pub_month_from_ads(session, doi, ads_token)
                    if pub_month == "00":
                        pub_month = ""

                    # Check if it's a conference
                    is_conference = False
                    conference_short_name = ""
                    if 'publication_info' in entry:
                        for pub_info in entry['publication_info']:
                            if 'conference_record' in pub_info or 'cnum' in pub_info:
                                is_conference = True
                                ref = pub_info.get('conference_record', {}).get('$ref')
                                if ref:
                                    try:
                                        async with session.get(ref, timeout=10) as conf_response:
                                            if conf_response.status == 200:
                                                conf_data = await conf_response.json()
                                                meta = conf_data.get('metadata', {})
                                                acronyms = meta.get('acronyms', [])
                                                addresses = meta.get('addresses', [])
                                                
                                                acronym = acronyms[0] if acronyms else ""
                                                city = ""
                                                if addresses and len(addresses) > 0:
                                                    cities = addresses[0].get('cities', [])
                                                    city = cities[0] if cities else ""
                                                
                                                conference_short_name = ", ".join(filter(None, [acronym, city]))
                                    except Exception as e:
                                        print(f"Error fetching conference info: {e}")
                                break

                    # Fetch BibTeX
                    async with session.get(bibtex_url, timeout=10) as bibtex_response:
                        if bibtex_response.status != 200:
                            print(f"Error fetching BibTeX: HTTP {bibtex_response.status}")
                            continue

                        bibtex_str = (await bibtex_response.text()).strip()
                        
                        # Modify entry type if it's a conference
                        if is_conference:
                            bibtex_str = bibtex_str.replace("@article", "@inproceedings", 1)

                        # Parse and update BibTeX entry
                        try:
                            # Create a new parser for each entry to avoid warnings
                            entry_parser = BibTexParser()
                            entry_parser.expect_multiple_parse = True
                            bib_db = bibtexparser.loads(bibtex_str, parser=entry_parser)
                            if not bib_db.entries:
                                print("No BibTeX entries found in response")
                                continue

                            bib_entry = bib_db.entries[0]
                            
                            # Update fields
                            if pub_year:
                                bib_entry["year"] = pub_year
                            if pub_month:
                                bib_entry["month"] = pub_month
                            if abstract:
                                bib_entry["abstract"] = abstract
                            
                            bib_entry["citation_count"] = str(citation_count)
                            
                            # Add InspireHEP ID
                            if inspirehep_id:
                                bib_entry["inspire"] = str(inspirehep_id)
                            
                            if is_conference and conference_short_name:
                                bib_entry["conference_name"] = conference_short_name

                            db.entries.append(bib_entry)
                            raw_entries.append(bibtex_str)
                            
                        except Exception as e:
                            print(f"Error parsing BibTeX entry: {e}")
                            continue

                except Exception as e:
                    print(f"Error processing entry {i+1}: {e}")
                    continue

            return db, raw_entries
            
    except asyncio.TimeoutError:
        print(f"Timeout error fetching {query}")
        return BibDatabase(), []
    except Exception as e:
        print(f"Error fetching {query}: {e}")
        return BibDatabase(), []

async def main():
    if len(sys.argv) < 3:
        print("Usage: python script.py <search_query> <output_file_base> (no extension)")
        print("Example: python script.py 'author:smith' my_bibliography")
        return

    search_query = sys.argv[1]
    output_file = sys.argv[2]
    
    # Parse existing BibTeX file
    existing_file = output_file + '.bib'
    print(f"Looking for existing file: {existing_file}")
    original_db = parse_existing_bibtex(existing_file)
    print(f"Original database has {len(original_db.entries)} entries")

    # Create session with reasonable timeouts
    timeout = aiohttp.ClientTimeout(total=60, connect=10)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        new_db, raw_bibtex_list = await fetch_bibtex_with_metadata(session, search_query)

    if not new_db.entries:
        sys.exit("No entries fetched from InspireHEP; leaving files untouched")

    print(f"Fetched {len(new_db.entries)} new entries")

    # Merge with existing entries
    merged_db = merge_entries(original_db, new_db)
    print(f"After merging: {len(merged_db.entries)} total entries")

    # Convert math delimiters for web compatibility
    print("Converting math delimiters from $ $ to \\( \\)...")
    merged_db = convert_math_in_database(merged_db)
    new_db = convert_math_in_database(new_db)  # Also convert the inspire-only version

    # Write InspireHEP-only .bib file
    inspire_file = output_file + '_inspire.bib'
    try:
        # Convert raw entries as well
        converted_raw_entries = [convert_math_delimiters(raw) for raw in raw_bibtex_list]
        
        with open(inspire_file, 'w', encoding='utf-8') as f:
            f.write("%% This BibTeX file was generated using InspireHEP fetcher script.\n")
            f.write(f"%% Search query: {search_query}\n")
            f.write(f"%% Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"%% Math delimiters converted from $ $ to \\( \\) for web compatibility\n")
            f.write(f"%% To reproduce this file, run:\n")
            f.write(f"%% python script.py \"{search_query}\" {output_file}\n\n")
            
            for raw in converted_raw_entries:
                f.write(raw.strip() + "\n\n")
        
        print(f"✓ Created InspireHEP-only file: {inspire_file}")
    except Exception as e:
        sys.exit(f"Error writing InspireHEP file: {e}")

    # Write merged .bib file
    merged_file = output_file + '.bib'
    try:
        writer = BibTexWriter()
        writer.indent = '  '
        writer.order_entries_by = ('ID',)
        
        with open(merged_file, 'w', encoding='utf-8') as f:
            f.write("%% This BibTeX file was generated using InspireHEP fetcher script.\n")
            f.write(f"%% Search query: {search_query}\n")
            f.write(f"%% Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
            f.write(f"%% Math delimiters converted from $ $ to \\( \\) for web compatibility\n")
            f.write(f"%% To reproduce this file, run:\n")
            f.write(f"%% python script.py \"{search_query}\" {output_file}\n\n")
            f.write(writer.write(merged_db))
        
        print(f"✓ Created merged file: {merged_file}")
        print(f"✓ Total entries in merged file: {len(merged_db.entries)}")
        
        # Show breakdown
        if len(original_db.entries) > 0:
            print(f"  - Original entries: {len(original_db.entries)}")
            
            # Count how many original entries were updated vs preserved unchanged
            original_ids = {entry['ID'] for entry in original_db.entries}
            new_ids = {entry['ID'] for entry in new_db.entries}
            
            updated_count = len(original_ids & new_ids)  # Intersection
            preserved_count = len(original_ids - new_ids)  # In original but not new
            truly_new_count = len(new_ids - original_ids)  # In new but not original
            
            if updated_count > 0:
                print(f"  - Updated entries: {updated_count}")
            if preserved_count > 0:
                print(f"  - Preserved local-only entries: {preserved_count}")
            if truly_new_count > 0:
                print(f"  - New entries from InspireHEP: {truly_new_count}")
        else:
            print(f"  - All {len(new_db.entries)} entries are new")
        
    except Exception as e:
        sys.exit(f"Error writing merged file: {e}")

if __name__ == "__main__":
    asyncio.run(main())
