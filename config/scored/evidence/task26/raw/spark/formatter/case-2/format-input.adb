procedure Coverage with SPARK_Mode is
   procedure Checked is
   begin
      null;
   end Checked;
   procedure Unchecked with SPARK_Mode => Off is
   begin
      null;
   end Unchecked;
begin
   Checked;
   Unchecked;
end Coverage;

