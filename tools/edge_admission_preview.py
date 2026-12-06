"""Run a local AdmissionReview simulation without network or Kubernetes writes."""
import argparse,json
from pathlib import Path
from backend.app.services.edge_admission import admission_review

def main():
    p=argparse.ArgumentParser();p.add_argument('input',nargs='?',default='infrastructure/edge-research/admission-review.example.json',type=Path);a=p.parse_args()
    with a.input.open('rb') as stream: raw=stream.read(262145)
    if len(raw)>262144:p.error('review too large')
    print(json.dumps(admission_review(json.loads(raw)),indent=2))
if __name__=='__main__':main()
