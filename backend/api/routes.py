import logging

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import Response

from backend.services.resume_parser import (
    FileParsingError,
    FileValidationError,
    parse_resume_file,
)

logger = logging.getLogger("ats_resume_scorer")

router = APIRouter(prefix="/api/v1", tags=["resume"])


@router.post("/generate-pdf")
async def generate_pdf_endpoint(analysis_data: dict = Body(...)):
    """Render the completed analysis as a downloadable PDF report."""
    if "ATS_score" not in analysis_data and "ats_score" not in analysis_data:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Analysis results are missing an ATS score.",
        )

    try:
        from backend.services.pdf_export import generate_combined_pdf
        from backend.services.report_generator import generate_html_reports

        html_reports = generate_html_reports(analysis_data)
        pdf_bytes = generate_combined_pdf(html_reports)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="ats_resume_report.pdf"'},
        )
    except Exception as err:
        logger.exception("PDF report generation failed")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Could not generate PDF report: {err}",
        ) from err


@router.post("/analyze-resume")
async def analyze_resume_endpoint(
    request: Request,
    resume: UploadFile = File(...),
    job_description: str = Form(""),
):
    """Extract and score an uploaded resume, optionally against a job description."""

    if not resume or not resume.filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No file uploaded or filename is missing.",
        )

    try:
        file_bytes = await resume.read()

        if not file_bytes:
            raise FileValidationError("Uploaded file is empty.")

        extracted_text, metadata = parse_resume_file(
            file_bytes, resume.filename
        )

        if not extracted_text.strip():
            raise FileParsingError("No readable text was found in the uploaded resume.")

        # The frontend expects the complete analysis payload (scores, feedback,
        # skills, etc.). Returning only extracted text caused every displayed
        # score to silently default to zero.
        from backend.services.resume_analyzer import analyze_full_resume

        analysis = analyze_full_resume(
            resume_text=extracted_text,
            nlp=request.app.state.nlp,
            embedder=request.app.state.embedder,
            job_description=job_description,
        )
        analysis.update({"status": "success", "text": extracted_text, "metadata": metadata})
        return analysis

    except (FileParsingError, FileValidationError) as err:
        logger.warning(f"File parsing error for {resume.filename}: {err}")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Could not read or parse the resume: {str(err)}",
        )

    except Exception as err:
        logger.exception("Resume analysis failed for %s", resume.filename)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Resume was uploaded but analysis failed: {str(err)}",
        ) from err
